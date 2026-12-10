"""知识图谱抽取管线后半段：确定性候选（`candidates.py`）→ LLM 归一化与关系判别 → 落库。

前半段是零 IO 纯函数，本段是唯一花钱的地方，所以闸门全压在这里：

- 成本闸：`app_settings('knowledge.extract_llm_enabled')` 为假时**一次模型都不调**，
  切片停在未抽取（`extracted_at` 为空），开关打开后原样重跑即可，不丢候选。
- 预算闸：每文档最多 `MAX_BATCHES_PER_DOC` 批；超出部分不丢，投一条带 `offset` 的新 job
  下次接着跑（候选是纯函数，同一批切片 + 同一批统计背景重算得到同一批切分，offset 才有
  意义 —— 续跑的 job 因此把背景切片 id 钉在 payload 里）。
- 水位闸：只取 `extracted_at` 为空的切片，全部批次跑完才 `mark_chunks_extracted`。

失败语义与 `agent/memory/reconcile.py` 同口径：
- JSON 解析失败 / 数量不匹配 / idx 越界 → 该批丢弃 + `logger.warning` + job `attempts+1`；
- 模型不可用或超时（单批 30s、总 90s）→ `fail_job`，候选停在 pending **不硬写**。

已落库的部分全部幂等（mentions `INSERT OR IGNORE` + evidence_count 重算 + weight/confidence
取 MAX），所以失败重放不会把计数翻倍。
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from . import graph_store, store
from .candidates import Cand, CandPair, CandidateSet, extract_candidates

logger = logging.getLogger(__name__)

JOB_EXTRACT = "extract"
LLM_ENABLED_KEY = "knowledge.extract_llm_enabled"

BATCH_ENTITIES = 20
BATCH_PAIRS = 30
MAX_BATCHES_PER_DOC = 10
SNIPPET_CHARS = 200
# 每条关系最多留几条证据：共现 300 次的关系写 300 行 200 字片段既撑爆 kb_relation_evidence
# 又没人会翻到第 300 条；权重仍按真实共现次数给（pair.cooc），证据只是「看得见的依据」。
MAX_EVIDENCE_PER_RELATION = 5
# 证据片段从命中位置往前留多少字符：片段要能看出「这两个实体确实挨在一起」。
_SNIPPET_LEAD = 60
# 统计背景：其它文档已抽取的切片只参与候选统计（频次 / PMI / 边界熵），不产出证据。
BACKGROUND_CHUNKS = 300
# 单文档切片上限按 chunker 的 2000 片设计；这里留一倍余量，超限只记 warning 不静默截断。
_CHUNK_SCAN_LIMIT = 5000

_CHUNK_TIMEOUT = 30.0
_TOTAL_TIMEOUT = 90.0
_TEMPERATURE = 0.2

_ENTITY_TYPES = graph_store.ENTITY_TYPES

_PROMPT = """\
你是知识图谱归一化引擎。输入是若干"候选实体"（idx 从 0 起，各附代表片段）与"候选关系对"\
（idx 从 0 起）。对每个候选实体给一个规范名与类型；对每个候选关系对判断是否存在真实语义关系。

- canonical: 该实体最常见的写法（保留大小写与内部符号，如 nginx.conf）。
- type: 只能取 person / org / product / host / concept / command / config 之一，\
不要自造「technology」「人物」这类取值域外的词。各档含义：person=人名/角色，org=组织/团队/公司，\
product=产品/项目/技术栈，host=主机/服务/域名/地址，command=命令/指令/操作，config=配置文件/配置项/参数，\
concept=确实无法归入以上任何档的抽象主题。每个实体挑最具体的一档；\
「看什么都填 concept」是错误输出，人名填 person、服务名填 host、软件名填 product。
- aliases: 同一实体的其它写法（候选串本身也放进来），没有就给 []。
- drop: 候选是碎片、虚词串或无意义串时为 true（该候选不入库）。
- 关系 src / dst 用候选实体 idx；type 用简短动词短语，挑最具体的行为\
（部署于 / 配置于 / 负责 / 属于 / 依赖 …），笼统的「相关」只在确实说不清时使用；\
confidence 取 0..1，证据不足就不要输出这条关系。
- evidence_idx: 支撑该关系的候选关系对 idx；关系不来自任何候选对时给 -1。

约束：不要凭空造候选里没有的实体；拿不准的实体宁可 drop=true 也不要给一个错的规范名。

严格输出 JSON，无其他内容：
{"entities":[{"idx":0,"canonical":"...","type":"host","aliases":["..."],"drop":false}],\
"relations":[{"src":0,"dst":1,"type":"部署于","confidence":0.8,"evidence_idx":0}]}
entities 数量必须等于候选实体数量且 idx 连续不重复；relations 可以是空数组。
"""


class ExtractError(RuntimeError):
    """抽取失败基类（调用方一律 fail_job，候选不硬写）。"""


class BatchRejected(ExtractError):
    """模型输出违反契约（解析失败 / 数量不匹配 / idx 越界）：该批整体丢弃。"""


class LLMUnavailable(ExtractError):
    """模型不可用或超时：候选停在 pending，等下一个 tick 重试。"""


@dataclass(frozen=True)
class Batch:
    """一批送模型的输入。`entities` 的下标就是 prompt 里的 idx，`pairs` 同理。"""

    entities: tuple[Cand, ...]
    pairs: tuple[CandPair, ...]


# ── 配置 ──


def llm_enabled() -> bool:
    """`app_settings('knowledge.extract_llm_enabled')`，缺省开启。

    走 `db.settings.bool_app_setting` —— 全库唯一的布尔设置解析口径（只有字面 "true"
    为真，脏值回默认），不在这里另起一份 `== "true"`。
    """
    from db.settings import bool_app_setting

    return bool_app_setting(LLM_ENABLED_KEY, True)


def _default_model_cfg() -> dict:
    from db.models_config import get_default_model

    return (
        get_default_model(mode="ssh", mask_key=False)
        or get_default_model(mask_key=False)
        or {}
    )


# ── 批切分 ──


def _build_batches(cset: CandidateSet) -> "list[Batch]":
    """关系对驱动切批：先把共现最强的对收进来，再补它的两端实体。

    候选对的两端必须与对同批，否则模型输出的 src/dst 无法落到本批实体上；按对切批能
    保证这一点，同时守住「每批 ≤20 实体 + ≤30 对」。同一实体可能出现在多批，重复归一化
    由 `graph_store` 的确定性合并吸收（mention 去重、计数不翻倍）。
    """
    by_text = {c.text: c for c in cset.entities}
    batches: list[Batch] = []
    used: set[str] = set()
    remaining = list(cset.pairs)
    while remaining:
        ents: list[Cand] = []
        ent_of: dict[str, Cand] = {}
        chosen: list[CandPair] = []
        rest: list[CandPair] = []
        for pair in remaining:
            need = [t for t in (pair.a, pair.b) if t not in ent_of and t in by_text]
            if len(chosen) >= BATCH_PAIRS or len(ents) + len(need) > BATCH_ENTITIES:
                rest.append(pair)
                continue
            for text in need:
                ent_of[text] = by_text[text]
                ents.append(by_text[text])
            chosen.append(pair)
        if not chosen:
            logger.warning("候选关系对 %d 条无法装进任何批次，本轮丢弃", len(rest))
            break
        batches.append(Batch(tuple(ents), tuple(chosen)))
        used.update(ent_of)
        remaining = rest

    leftover = [c for c in cset.entities if c.text not in used]
    for i in range(0, len(leftover), BATCH_ENTITIES):
        batches.append(Batch(tuple(leftover[i:i + BATCH_ENTITIES]), ()))
    return batches


def _snippet(cand: Cand, texts: "dict[str, str]") -> str:
    """代表片段：候选串出现次数最多的切片，截 200 字符。"""
    best_id, best_n = "", -1
    for cid in cand.chunk_ids:
        body = texts.get(cid) or ""
        n = body.lower().count(cand.text)
        if n > best_n:
            best_id, best_n = cid, n
    return (texts.get(best_id) or "")[:SNIPPET_CHARS]


def _evidence_snippet(body: str, a: str, b: str) -> str:
    """关系证据片段对准关系两端：切点头 200 字多半压根不含这两个实体，点了也看不出依据。"""
    low = body.lower()
    hits = [pos for pos in (low.find(a), low.find(b)) if pos >= 0]
    start = max(0, min(hits) - _SNIPPET_LEAD) if hits else 0
    return body[start:start + SNIPPET_CHARS]


def _batch_block(batch: Batch, texts: "dict[str, str]") -> str:
    lines = ["候选实体:"]
    for i, cand in enumerate(batch.entities):
        lines.append(f"[{i}] {cand.text}（出现 {cand.freq} 次）代表片段: {_snippet(cand, texts)}")
    if batch.pairs:
        lines.append("候选关系对:")
        for j, pair in enumerate(batch.pairs):
            lines.append(f"[{j}] {pair.a} ↔ {pair.b}（共现 {pair.cooc} 次）")
    else:
        lines.append("候选关系对: 无")
    return "\n".join(lines)


# ── 模型调用 ──


def _llm_helpers():
    """局部导入：post_processor 顶层会拉起 database，且 knowledge 不该在导入期依赖它。"""
    from post_processor import _call_llm_with_timeout, _extract_json

    return _call_llm_with_timeout, _extract_json


async def _call_llm(block: str, model_cfg: dict) -> "str | None":
    from safe_tokens import safe_max_tokens

    try:
        call_llm, _extract = _llm_helpers()
    except ImportError as e:
        raise LLMUnavailable(f"LLM 调用层不可用: {e}") from e

    model_id = model_cfg.get("id") or model_cfg.get("model_id") or ""
    prompt_text = _PROMPT + "\n\n" + block
    try:
        base_budget = int(model_cfg.get("max_output_tokens") or 0) or 1024
    except (TypeError, ValueError):
        base_budget = 1024
    budget = safe_max_tokens(
        model_cfg.get("max_tokens"), prompt_text, max_output_tokens=base_budget
    ) or base_budget
    return await call_llm(
        messages=[
            {"role": "system", "content": "你是精确的知识图谱归一化引擎，只输出 JSON。"},
            {"role": "user", "content": prompt_text},
        ],
        model_cfg=model_cfg, model_id=model_id,
        temperature=_TEMPERATURE, max_tokens=budget,
        chunk_timeout=_CHUNK_TIMEOUT, total_timeout=_TOTAL_TIMEOUT,
        task_name="kb_graph_extract",
        thinking="off",
    )


def _parse_payload(text: str) -> dict:
    _call_llm, extract_json = _llm_helpers()
    try:
        parsed = json.loads(extract_json(text))
    except (json.JSONDecodeError, ValueError) as e:
        raise BatchRejected(f"JSON 解析失败: {e}") from e
    if not isinstance(parsed, dict):
        raise BatchRejected("输出不是 JSON 对象")
    return parsed


def _is_idx(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _confidence(raw: Any) -> float:
    try:
        num = float(raw)
    except (TypeError, ValueError):
        logger.warning("关系 confidence=%r 不是数字，按 0.5 处理", raw)
        return 0.5
    return max(0.0, min(1.0, num))


def _validate(payload: dict, batch: Batch) -> "tuple[list[dict[str, Any]], list[dict[str, Any]]]":
    """按 prompt 契约校验模型输出；违约整批丢弃（BatchRejected）。"""
    ents = payload.get("entities")
    if not isinstance(ents, list):
        raise BatchRejected("缺 entities 数组")
    if len(ents) != len(batch.entities):
        raise BatchRejected(
            f"实体数量不匹配：期望 {len(batch.entities)}，实得 {len(ents)}"
        )
    out_ents: list[dict[str, Any]] = []
    seen: set[int] = set()
    off_type: list[str] = []
    for item in ents:
        if not isinstance(item, dict):
            raise BatchRejected("entities 元素不是对象")
        idx = item.get("idx")
        if not _is_idx(idx) or not 0 <= idx < len(batch.entities):
            raise BatchRejected(f"实体 idx 越界: {idx!r}")
        if idx in seen:
            raise BatchRejected(f"实体 idx 重复: {idx}")
        seen.add(idx)
        drop = bool(item.get("drop"))
        canonical = str(item.get("canonical") or "").strip()
        if not drop and not canonical:
            raise BatchRejected(f"实体 idx={idx} 缺 canonical 且未标记 drop")
        etype = str(item.get("type") or "").strip()
        if etype not in _ENTITY_TYPES:
            # 回落本身是对的（不让整批作废），但必须留痕：类型全被吞成 concept 时，
            # 图谱就退化成「一个色的点」，而这正是最难从界面上看出来的那种坏数据。
            off_type.append(etype or "<缺 type>")
            etype = "concept"
        aliases = item.get("aliases") or []
        if not isinstance(aliases, list):
            raise BatchRejected(f"实体 idx={idx} 的 aliases 不是数组")
        out_ents.append({
            "idx": idx, "canonical": canonical, "type": etype,
            "aliases": [str(a) for a in aliases], "drop": drop,
        })
    if off_type:
        logger.warning(
            "本批 %d 个实体的 type 不在取值域 %s 内（收到 %s），已按 concept 落库",
            len(off_type), "/".join(_ENTITY_TYPES),
            "、".join(sorted(set(off_type)))[:120],
        )

    rels = payload.get("relations") or []
    if not isinstance(rels, list):
        raise BatchRejected("relations 不是数组")
    out_rels: list[dict[str, Any]] = []
    for item in rels:
        if not isinstance(item, dict):
            raise BatchRejected("relations 元素不是对象")
        src, dst = item.get("src"), item.get("dst")
        for label, value in (("src", src), ("dst", dst)):
            if not _is_idx(value) or not 0 <= value < len(batch.entities):
                raise BatchRejected(f"关系 {label} idx 越界: {value!r}")
        ev = item.get("evidence_idx", -1)
        if ev is None:
            ev = -1
        if not _is_idx(ev) or not -1 <= ev < len(batch.pairs):
            raise BatchRejected(f"关系 evidence_idx 越界: {ev!r}")
        rtype = str(item.get("type") or "").strip()
        if not rtype:
            raise BatchRejected(f"关系 {src}->{dst} 缺 type")
        out_rels.append({
            "src": src, "dst": dst, "type": rtype[:60],
            "confidence": _confidence(item.get("confidence")), "evidence_idx": ev,
        })
    return out_ents, out_rels


# ── 落库 ──


def _entity_confidence(cand: Cand) -> float:
    """实体置信度由确定性证据给（候选已过频次 / PMI / 边界熵三道剪枝）。

    不采信模型给的实体置信度 —— prompt 契约里没有这个字段，模型自评的分数没有可比口径。
    三项证据各加一档，0.45 起步、最高 0.9；单项证据都弱的新实体停在 0.5 以下，
    前端按「待确认」标出来等人工校正。
    """
    score = 0.45
    if cand.freq >= 5:
        score += 0.15
    if cand.pmi >= 4.0:
        score += 0.15
    if cand.entropy >= 2.0:
        score += 0.15
    return round(min(0.9, score), 3)


def _apply_batch(batch: Batch, ents: "list[dict[str, Any]]", rels: "list[dict[str, Any]]",
                 texts: "dict[str, str]", doc_id: str) -> dict:
    counters = {
        "entities": 0, "mentions": 0, "relations": 0,
        "evidence": 0, "dropped": 0, "skipped_relations": 0,
    }
    eid_by_idx: dict[int, str] = {}
    for item in ents:
        cand = batch.entities[item["idx"]]
        if item["drop"]:
            counters["dropped"] += 1
            continue
        eid = graph_store.upsert_entity(
            item["canonical"], type=item["type"],
            aliases=[*item["aliases"], cand.text],
            confidence=_entity_confidence(cand),
        )
        eid_by_idx[item["idx"]] = eid
        rows = []
        for cid in cand.chunk_ids:
            body = texts.get(cid) or ""
            pos = body.lower().find(cand.text)
            if pos < 0:
                logger.debug("候选 %r 在切片 %s 里找不到原文偏移，跳过该 mention", cand.text, cid)
                continue
            rows.append({
                "chunk_id": cid, "doc_id": doc_id, "surface": cand.text, "offset": pos,
            })
        counters["mentions"] += graph_store.add_mentions(eid, rows)
        counters["entities"] += 1

    for item in rels:
        src_id = eid_by_idx.get(item["src"])
        dst_id = eid_by_idx.get(item["dst"])
        if not src_id or not dst_id:
            logger.warning(
                "关系 %s->%s 的端点被模型标了 drop，本条关系不写",
                item["src"], item["dst"],
            )
            counters["skipped_relations"] += 1
            continue
        if src_id == dst_id:
            logger.warning("关系两端归一到同一实体 %s，本条关系不写", src_id)
            counters["skipped_relations"] += 1
            continue
        pair = batch.pairs[item["evidence_idx"]] if item["evidence_idx"] >= 0 else None
        weight = float(pair.cooc) if pair else 1.0
        rid = graph_store.upsert_relation(
            src_id, dst_id, item["type"], weight=weight, confidence=item["confidence"],
        )
        ev_rows = []
        if pair:
            for cid in pair.chunk_ids[:MAX_EVIDENCE_PER_RELATION]:
                body = texts.get(cid)
                if body is None:
                    continue
                ev_rows.append({
                    "chunk_id": cid,
                    "snippet": _evidence_snippet(body, pair.a, pair.b),
                    "confidence": item["confidence"],
                })
            if len(pair.chunk_ids) > MAX_EVIDENCE_PER_RELATION:
                logger.debug(
                    "关系 %s 共现 %d 片，证据只留前 %d 片（权重仍按真实共现次数）",
                    rid, len(pair.chunk_ids), MAX_EVIDENCE_PER_RELATION,
                )
        counters["evidence"] += graph_store.add_relation_evidence(rid, ev_rows)
        counters["relations"] += 1
    return counters


# ── 管线入口 ──


def _pending_chunks(doc_id: str) -> "list[dict[str, Any]]":
    rows = store.list_chunks(doc_id, limit=_CHUNK_SCAN_LIMIT)
    if len(rows) >= _CHUNK_SCAN_LIMIT:
        logger.warning(
            "文档 %s 切片数触及扫描上限 %d，本轮只覆盖前 %d 片",
            doc_id, _CHUNK_SCAN_LIMIT, _CHUNK_SCAN_LIMIT,
        )
    return [r for r in rows if not r.get("extracted_at")]


def _background_chunks(doc_id: str, ids: "list[str] | None") -> "list[tuple[str, str]]":
    """统计背景：默认现取一批已抽取的其它文档切片；续跑时用 job 里钉住的那一批。

    续跑必须复用同一批背景 —— 背景一变，候选集与切批就变了，`offset` 也就失去意义。
    """
    if ids is None:
        return store.sample_extracted_chunks(doc_id, BACKGROUND_CHUNKS)
    rows = store.get_chunks([str(i) for i in ids])
    return [(r["id"], r.get("content") or "") for r in rows]


async def extract_document(
    doc_id: str,
    *,
    model_cfg: "dict | None" = None,
    enabled: "bool | None" = None,
    max_batches: int = MAX_BATCHES_PER_DOC,
    offset: int = 0,
    background_ids: "list[str] | None" = None,
) -> dict:
    """对一篇文档跑抽取。`offset` 续跑上次因预算闸没跑完的批次。

    返回计数与 `remaining`（预算闸拦下的批数）；`remaining > 0` 时**不**落
    `extracted_at`，由 `run_extract_job` 投后续 job。
    """
    result: dict[str, Any] = {
        "doc_id": doc_id, "chunks": 0, "batches_total": 0, "batches_run": 0,
        "offset": int(offset), "remaining": 0, "entities": 0, "mentions": 0,
        "relations": 0, "evidence": 0, "dropped": 0, "skipped_relations": 0,
        "deferred": False, "skipped": "", "background": 0, "background_ids": [],
    }
    chunks = await asyncio.to_thread(_pending_chunks, doc_id)
    result["chunks"] = len(chunks)
    if not chunks:
        result["skipped"] = "no_pending_chunks"
        return result
    if enabled is None:
        enabled = await asyncio.to_thread(llm_enabled)
    if not enabled:
        result["skipped"] = "llm_disabled"
        return result

    texts = {c["id"]: (c.get("content") or "") for c in chunks}
    background = await asyncio.to_thread(_background_chunks, doc_id, background_ids)
    result["background"] = len(background)
    result["background_ids"] = [cid for cid, _text in background]
    cset = await asyncio.to_thread(
        extract_candidates,
        [(cid, texts[cid]) for cid in texts],
        background=background,
    )
    batches = _build_batches(cset)
    result["batches_total"] = len(batches)
    if not batches or offset >= len(batches):
        result["skipped"] = "no_candidates" if not batches else "offset_beyond_batches"
        await asyncio.to_thread(store.mark_chunks_extracted, list(texts))
        return result

    window = batches[offset: offset + max(0, int(max_batches))]
    result["remaining"] = max(0, len(batches) - offset - len(window))
    cfg = model_cfg if model_cfg is not None else await asyncio.to_thread(_default_model_cfg)
    if not cfg:
        raise LLMUnavailable("未配置默认模型，知识图谱抽取不可用")

    for i, batch in enumerate(window):
        text = await _call_llm(_batch_block(batch, texts), cfg)
        if text is None:
            raise LLMUnavailable(f"第 {offset + i} 批 LLM 不可用或超时")
        try:
            ents, rels = _validate(_parse_payload(text), batch)
        except BatchRejected as e:
            logger.warning("知识图谱抽取第 %d 批被丢弃: %s", offset + i, e)
            raise
        counters = await asyncio.to_thread(
            _apply_batch, batch, ents, rels, texts, doc_id
        )
        for key, value in counters.items():
            result[key] = result.get(key, 0) + value
        result["batches_run"] += 1

    if result["remaining"] == 0:
        await asyncio.to_thread(store.mark_chunks_extracted, list(texts))
    else:
        result["deferred"] = True
        logger.info(
            "文档 %s 抽取受预算闸限制：已跑 %d 批，剩 %d 批留后续 job",
            doc_id, result["batches_run"], result["remaining"],
        )
    if result["entities"]:
        await asyncio.to_thread(graph_store.suggest_merges)
    return result


async def run_extract_job(
    job: dict,
    *,
    model_cfg: "dict | None" = None,
    enabled: "bool | None" = None,
) -> dict:
    """消费一条 `kb_jobs(kind='extract')`：成功 finish，失败 fail_job（attempts+1）。"""
    try:
        payload = json.loads(job.get("payload") or "{}")
    except (TypeError, ValueError) as e:
        logger.warning("extract job %s 的 payload 不是合法 JSON: %s", job.get("id"), e)
        payload = {}
    doc_id = job.get("doc_id") or payload.get("doc_id")
    if not doc_id:
        store.fail_job(job["id"], "extract job 缺 doc_id")
        return {"failed": True, "error": "extract job 缺 doc_id"}
    try:
        offset = int(payload.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    bg_ids = payload.get("background_ids")
    if not isinstance(bg_ids, list):
        bg_ids = None
    try:
        result = await extract_document(
            doc_id, model_cfg=model_cfg, enabled=enabled, offset=max(0, offset),
            background_ids=bg_ids,
        )
    except Exception as e:
        logger.warning("知识图谱抽取 job %s 失败: %s", job.get("id"), e)
        store.fail_job(job["id"], str(e))
        return {"failed": True, "error": str(e)}
    if result["skipped"] == "llm_disabled":
        # 总开关关着：既不调模型也不结单，job 留在 pending，开关打开后原样重跑。
        return result
    if result["deferred"]:
        store.enqueue_job(
            JOB_EXTRACT, doc_id, {
                "offset": result["offset"] + result["batches_run"],
                # 续跑钉住同一批统计背景，否则候选集与切批会变、offset 失去意义
                "background_ids": result["background_ids"],
            }
        )
    store.finish_job(job["id"])
    return result
