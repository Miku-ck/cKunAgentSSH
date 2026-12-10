"""用户风格画像（检索/表达加权信号，非人格）—— 确定性增量更新（**全程 0 次 LLM**）。

为什么不复用 `agent/memory/blocks.py`：`blocks.allowed_key` 是固定键空间白名单
（user-preferences / agent-rules / host-profile:{id}），风格画像的 key 是开放集；
块是自由文本，写入侧按**字符**限长却按 **token** 注入（超预算整块丢弃，见
`blocks.render_for_context`）；风格画像要的是结构化 + 可单测的增量更新 + 防漂移，
塞进一段自由文本会丢掉全部确定性。

画像只影响表达层（用词 / 句长 / 详略）：本模块只产出 `kb_user_profile` 行，
不覆盖引用纪律与安全约束 —— 注入与否由 prompt 装配层决定，本模块不越权。

依赖方向：只取 `agent.memory.text` 的字类正则、本包 `candidates` 的中文串/停用字口径
与 `ingest.redact`（入库前脱敏），不 import bot.* / routes.* / agent.tools.*。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from agent.memory.text import _CJK_RE, _WORD_RE
from db import _conn as _conn_mod
from db._util import _new_id, _now

from . import store
from .candidates import _CJK_RUN_RE, _STOP_CHARS

logger = logging.getLogger(__name__)

KIND_LEXICON = "lexicon"
KIND_PREFERENCE = "preference"
KIND_DOMAIN = "domain"
KIND_STYLE = "style"

SCORE_INIT = 0.3        # 新项起点：一次证据不足以当结论，但也不该从地板起步
SCORE_STEP = 0.05       # 每条新证据的增量
SCORE_MAX = 1.0
SCORE_FLOOR = 0.2       # 地板：不淘汰，只是「别太当真」
DECAY_PER_MONTH = 0.05
DECAY_IDLE_DAYS = 30    # 满 30 天没有新证据才开始降
MAX_ITEMS = 200
_HITS_CAP = 4           # 单批证据折算上限，防止一条刷屏消息把 score 直接顶满
_TOP_TERMS = 12
_TOP_DOMAINS = 8
_MIN_TERM_FREQ = 2      # 批内只出现一次的词不算「习惯」
_ENTITY_SCAN_LIMIT = 300
_AUDIT_TYPE = "user_profile"
_CURSOR_KEY = "knowledge.profile.cursor"
_USER_MSG_TABLES = ("messages", "bot_messages")
# Agent 侧会往 messages 里塞「[系统] …」的合成 user 消息（自动接续目标等），
# 那不是用户说的话，计进画像会把系统口吻学成用户口吻。
_SYNTHETIC_PREFIX = "[系统]"

_SENT_RE = re.compile(r"[。！？!?\n]+")
_PARA_RE = re.compile(r"\n\s*\n")
_LIST_RE = re.compile(r"(?m)^\s*(?:[-*+•]|\d+[.)、])\s")
_PUNCT_RE = re.compile(r"[，。！？；：、,.;:!?~…—]")
_WS_RE = re.compile(r"\s+")
# 偏好模式自写一份（不 import bot）：只认显式祈使/喜好标记，捕获标记后的整句，
# 保留否定极性 —— 「别再啰嗦」抽成「啰嗦」会把意思反过来。
_PREF_MARKERS = (
    "以后都", "以后请", "以后别", "以后不要", "别再", "不要再", "我喜欢", "我偏好", "我习惯",
)
_PREF_RE = re.compile("(" + "|".join(_PREF_MARKERS) + r")([^。！？!?\n]{1,40})")


def _conn():
    return _conn_mod._get_conn()


def _bump(score: float, hits: int) -> float:
    return min(SCORE_MAX, float(score) + SCORE_STEP * min(max(int(hits), 1), _HITS_CAP))


# ── 确定性统计 ──


def _stats(texts: "Sequence[str]") -> "dict[str, float]":
    """句长 / 段落 / 列表 / 标点密度 / 中英混用比例。零 IO、零模型。"""
    n = 0
    chars = 0
    paras = 0
    listed = 0
    punct = 0
    cjk = 0
    latin = 0
    sent_lens: list[int] = []
    for raw in texts:
        body = str(raw or "").strip()
        if not body:
            continue
        n += 1
        chars += len(body)
        sent_lens.extend(len(s) for s in _SENT_RE.split(body) if s.strip())
        paras += max(1, len([p for p in _PARA_RE.split(body) if p.strip()]))
        if _LIST_RE.search(body):
            listed += 1
        punct += len(_PUNCT_RE.findall(body))
        cjk += len(_CJK_RE.findall(body))
        latin += sum(len(w) for w in _WORD_RE.findall(body))
    if not n:
        return {}
    return {
        "messages": float(n),
        "avg_sentence": (sum(sent_lens) / len(sent_lens)) if sent_lens else 0.0,
        "avg_paragraphs": paras / n,
        "list_ratio": listed / n,
        "punct_ratio": (punct / chars) if chars else 0.0,
        "mixed_ratio": (latin / (cjk + latin)) if (cjk + latin) else 0.0,
    }


def _buckets(stats: "dict[str, float]") -> "dict[str, str]":
    """统计量 → 档位（借 bot/expression_dna.py 的「档位即取值」思路，不 import 它）。"""
    if not stats:
        return {}
    avg = stats["avg_sentence"]
    paras = stats["avg_paragraphs"]
    ratio = stats["list_ratio"]
    punct = stats["punct_ratio"]
    mixed = stats["mixed_ratio"]
    return {
        "style:sentence": "short" if avg < 20 else ("long" if avg > 60 else "mixed"),
        "style:paragraph": "single" if paras < 1.3 else ("few" if paras < 2.2 else "multi"),
        "style:list": "none" if ratio == 0 else ("sometimes" if ratio < 0.3 else "often"),
        "lexicon:punct": "sparse" if punct < 0.03 else ("normal" if punct < 0.10 else "dense"),
        "lexicon:mixed": "zh" if mixed < 0.1 else ("mixed" if mixed < 0.4 else "en"),
    }


def _terms(text: str) -> "list[str]":
    """中文重叠 2-gram + 英文词（口径与 candidates / memory.text 一致），含停用字的丢掉。"""
    out: list[str] = [w.lower() for w in _WORD_RE.findall(text)]
    for run in _CJK_RUN_RE.findall(text):
        out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return [t for t in out if not any(ch in _STOP_CHARS for ch in t)]


def _lexicon_terms(texts: "Sequence[str]") -> "list[tuple[str, int]]":
    counter: Counter = Counter()
    for t in texts:
        counter.update(_terms(t))
    ranked = [(term, n) for term, n in counter.items() if n >= _MIN_TERM_FREQ]
    ranked.sort(key=lambda x: (-x[1], x[0]))
    return ranked[:_TOP_TERMS]


def _preferences(texts: "Sequence[str]") -> "list[tuple[str, str]]":
    """确定性模式抽偏好：返回 [(key, 原句)]，同批内同 key 只计一次。"""
    found: dict[str, str] = {}
    for t in texts:
        for m in _PREF_RE.finditer(t):
            phrase = m.group(0).strip()
            key = "pref:" + _WS_RE.sub("", phrase).lower()[:60]
            found.setdefault(key, phrase)
    return sorted(found.items())


def _domains(conn, texts: "Sequence[str]") -> "list[tuple[str, str, int]]":
    """用户消息与 kb_entities 的命中频次 top-N：返回 [(key, 实体名, 命中数)]。"""
    try:
        rows = conn.execute(
            "SELECT name, norm_key, aliases FROM kb_entities WHERE status = 'active' "
            "ORDER BY mention_count DESC, norm_key LIMIT ?",
            (_ENTITY_SCAN_LIMIT,),
        ).fetchall()
    except sqlite3.Error as e:
        # 图谱表还没数据 / 未建：domain 维度本轮跳过，其余三维照常
        logger.debug("读 kb_entities 失败，domain 维度跳过: %s", e)
        return []

    joined = "\n".join(texts).lower()
    hits: Counter = Counter()
    names: dict[str, str] = {}
    for r in rows:
        surfaces = {str(r["name"] or "").strip()}
        try:
            aliases = json.loads(r["aliases"] or "[]")
        except (TypeError, ValueError):
            # aliases 是 JSON 文本，历史手改/截断留下的脏值不该让整个维度崩
            aliases = []
        if isinstance(aliases, list):
            surfaces.update(str(a).strip() for a in aliases)
        count = sum(joined.count(s.lower()) for s in surfaces if len(s) >= 2)
        if count:
            hits[r["norm_key"]] = count
            names[r["norm_key"]] = str(r["name"] or "")
    ranked = sorted(hits.items(), key=lambda x: (-x[1], x[0]))[:_TOP_DOMAINS]
    return [(f"domain:{k}", names[k], n) for k, n in ranked]


# ── 落库 ──


def _make_room(conn, audits: list, protect: "set[str]") -> bool:
    """总量上限：满了就淘汰「分最低、最久没新证据、非 pinned」的一条。

    `protect` 是本批刚建的项：不保护的话，新项分最低，会被同批的下一条证据
    立刻挤掉（满表时一批新证据只活下来最后一条）。返回 False = 一条都淘汰不掉
    （全是 pinned 或全受保护），调用方放弃本条新证据。
    """
    total = conn.execute("SELECT COUNT(*) FROM kb_user_profile").fetchone()[0]
    if total < MAX_ITEMS:
        return True
    exclude = ""
    params: tuple = ()
    if protect:
        exclude = f" AND id NOT IN ({','.join('?' * len(protect))})"
        params = tuple(protect)
    victim = conn.execute(
        "SELECT id, key, score FROM kb_user_profile WHERE pinned = 0"
        f"{exclude} ORDER BY score ASC, last_seen ASC, key ASC LIMIT 1",
        params,
    ).fetchone()
    if victim is None:
        logger.warning("画像已达上限 %d 条且无可淘汰项，丢弃本条新证据", MAX_ITEMS)
        return False
    conn.execute("DELETE FROM kb_user_profile WHERE id = ?", (victim["id"],))
    audits.append((victim["id"], "EVICT", f"{float(victim['score']):.4f}", "", victim["key"]))
    return True


def _apply(
    kind: str, key: str, value: str, hits: int, now: str, audits: list, protect: "set[str]"
) -> "str | None":
    """把一条证据并进画像；返回 item id，被跳过（pinned / 容量满）返回 None。"""
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT id, value, score, evidence_count, pinned FROM kb_user_profile WHERE key = ?",
            (key,),
        ).fetchone()
        if row is not None and int(row["pinned"]):
            # pinned 是用户显式保留：学习器一个字段都不许动（连 evidence_count 也不加，
            # 否则「用户钉住的结论」会被后续统计悄悄重新加权）
            logger.debug("画像项 %s 已 pinned，跳过本条证据", key)
            return None
        n = max(1, int(hits))
        if row is None:
            if not _make_room(conn, audits, protect):
                return None
            item_id = f"kp-{_new_id()}"
            conn.execute(
                "INSERT INTO kb_user_profile (id, kind, key, value, score, evidence_count, "
                "pinned, first_seen, last_seen, updated_at) VALUES (?,?,?,?,?,?,0,?,?,?)",
                (item_id, kind, key, value, _bump(SCORE_INIT, n), n, now, now, now),
            )
            protect.add(item_id)
            action, old = "ADD", None
        else:
            item_id = row["id"]
            conn.execute(
                "UPDATE kb_user_profile SET value = ?, score = ?, evidence_count = ?, "
                "last_seen = ?, updated_at = ? WHERE id = ?",
                (value, _bump(row["score"], n), int(row["evidence_count"]) + n, now, now, item_id),
            )
            action, old = "OBSERVE", str(row["value"] or "")
        conn.commit()
    finally:
        conn.close()
    audits.append((item_id, action, old, value, key))
    return item_id


def _flush(audits: list, actor: str) -> None:
    """审计在业务写 commit 之后落（store.write_audit 自己开连接并 commit，
    放进事务里会把半截写入一起提交）。"""
    for item_id, action, old, new, reason in audits:
        store.write_audit(
            _AUDIT_TYPE, item_id, action, actor=actor,
            old_value=old, new_value=new, reason=reason,
        )


# ── 对外入口 ──


def observe(
    texts: "Sequence[str]",
    *,
    now: "str | None" = None,
    actor: str = "style_learner",
) -> "dict[str, int]":
    """把一批**新**用户消息折算成画像增量。

    调用方保证同一批文本不重复投喂（走 ingest 时由游标保证）：score 只在有
    新证据时上升，重复投喂等于伪造新证据。
    """
    ts = now or _now()
    # 入库前脱敏：画像会原样留下偏好原句与词项，用户消息里的凭据 / 私钥 / 带口令的
    # URL 不该因此变成长期存着的「画像」。
    from .ingest import redact

    bodies = [redact(str(t or "").strip()) for t in (texts or ())]
    bodies = [b for b in bodies if b and not b.startswith(_SYNTHETIC_PREFIX)]
    summary = {"messages": len(bodies), "applied": 0, "skipped": 0}
    if not bodies:
        return summary

    stats = _stats(bodies)
    signals: list[tuple[str, str, str, int]] = []
    for key, value in _buckets(stats).items():
        kind = KIND_STYLE if key.startswith("style:") else KIND_LEXICON
        signals.append((kind, key, value, int(stats["messages"])))
    for term, n in _lexicon_terms(bodies):
        signals.append((KIND_LEXICON, f"lexicon:term:{term}", term, n))
    for key, phrase in _preferences(bodies):
        signals.append((KIND_PREFERENCE, key, phrase, 1))

    conn = _conn()
    try:
        for key, name, n in _domains(conn, bodies):
            signals.append((KIND_DOMAIN, key, name, n))
    finally:
        conn.close()

    audits: list = []
    protect: set[str] = set()
    for kind, key, value, hits in signals:
        item_id = _apply(kind, key, value, hits, ts, audits, protect)
        if item_id is None:
            summary["skipped"] += 1
        else:
            summary["applied"] += 1
    _flush(audits, actor)
    return summary


def _idle_months(last_seen: object, now: str) -> int:
    try:
        a = datetime.strptime(str(last_seen), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        b = datetime.strptime(str(now), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        # 脏时间戳（手改库 / 迁移残留）不该让整轮衰减崩掉，按「无空闲」处理
        logger.debug("画像时间戳无法解析（last_seen=%r now=%r），跳过衰减", last_seen, now)
        return 0
    days = (b - a).days
    return days // DECAY_IDLE_DAYS if days >= DECAY_IDLE_DAYS else 0


def decay(*, now: "str | None" = None, actor: str = "style_learner") -> int:
    """30 天无新证据 → 按 0.05/月 降分，地板 0.2 且不淘汰；pinned 一律不动。

    返回实际改动的条数。**只降不升**：这是「没有新证据」时唯一的写入口。
    """
    ts = now or _now()
    audits: list = []
    updates: list[tuple[float, str, str]] = []
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, key, score, last_seen FROM kb_user_profile "
            "WHERE pinned = 0 AND score > ?",
            (SCORE_FLOOR,),
        ).fetchall()
        for r in rows:
            months = _idle_months(r["last_seen"], ts)
            if months <= 0:
                continue
            old = float(r["score"])
            new = max(SCORE_FLOOR, old - DECAY_PER_MONTH * months)
            if abs(new - old) < 1e-9:
                continue
            updates.append((new, ts, r["id"]))
            audits.append((r["id"], "DECAY", f"{old:.4f}", f"{new:.4f}", r["key"]))
        if updates:
            conn.executemany(
                "UPDATE kb_user_profile SET score = ?, updated_at = ? WHERE id = ?", updates
            )
            conn.commit()
    finally:
        conn.close()
    _flush(audits, actor)
    return len(updates)


def list_profile(
    kind: "str | None" = None, limit: int = 50, offset: int = 0
) -> "list[dict[str, Any]]":
    """画像列表（pinned 优先，其次按 score 降序；同分按 key 排，输出稳定）。"""
    conn = _conn()
    try:
        if kind:
            rows = conn.execute(
                "SELECT * FROM kb_user_profile WHERE kind = ? "
                "ORDER BY pinned DESC, score DESC, key ASC LIMIT ? OFFSET ?",
                (kind, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM kb_user_profile "
                "ORDER BY pinned DESC, score DESC, key ASC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_item(item_id: str) -> "dict[str, Any] | None":
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM kb_user_profile WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_item(
    item_id: str,
    *,
    value: "str | None" = None,
    pinned: "int | None" = None,
    actor: str = "user",
) -> "dict[str, Any] | None":
    """用户显式编辑（改 value / 置顶）。这是唯一允许改 pinned 项的入口。"""
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM kb_user_profile WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            return None
        new_value = str(row["value"] or "") if value is None else str(value)
        new_pinned = int(row["pinned"]) if pinned is None else (1 if int(pinned) else 0)
        conn.execute(
            "UPDATE kb_user_profile SET value = ?, pinned = ?, updated_at = ? WHERE id = ?",
            (new_value, new_pinned, _now(), item_id),
        )
        conn.commit()
        updated = dict(conn.execute(
            "SELECT * FROM kb_user_profile WHERE id = ?", (item_id,)
        ).fetchone())
        old_value = json.dumps(
            {"value": row["value"], "pinned": row["pinned"]}, ensure_ascii=False
        )
    finally:
        conn.close()
    store.write_audit(
        _AUDIT_TYPE, item_id, "EDIT", actor=actor,
        old_value=old_value,
        new_value=json.dumps({"value": new_value, "pinned": new_pinned}, ensure_ascii=False),
        reason=str(row["key"] or ""),
    )
    return updated


# ── 从会话表取新证据 ──


def _read_cursor(conn) -> "dict[str, Any]":
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (_CURSOR_KEY,)
        ).fetchone()
        if row and row[0]:
            data = json.loads(row[0])
            if isinstance(data, dict):
                return data
    except (sqlite3.Error, TypeError, ValueError) as e:
        logger.debug("读画像游标失败，按从头开始处理: %s", e)
    return {}


def _collect(conn, table: str, cursor: "dict[str, Any]", limit: int):
    """按 (created_at, id) 游标取一批 user 消息；表不可用时降级返回空。"""
    _conn_mod._assert_sql_ident(table)
    at = str(cursor.get("at") or "")
    cid = str(cursor.get("id") or "")
    try:
        rows = conn.execute(
            f"SELECT id, content, created_at FROM {table} WHERE role = 'user' "
            "AND (created_at > ? OR (created_at = ? AND id > ?)) "
            "ORDER BY created_at, id LIMIT ?",
            (at, at, cid, limit),
        ).fetchall()
    except sqlite3.Error as e:
        logger.debug("读 %s 的用户消息失败，跳过该表: %s", table, e)
        return [], cursor
    texts = [str(r["content"] or "") for r in rows]
    if rows:
        cursor = {"at": rows[-1]["created_at"], "id": rows[-1]["id"]}
    return texts, cursor


def ingest(limit: int = 200, *, now: "str | None" = None) -> "dict[str, int]":
    """按游标拉取**新**用户消息（messages + bot_messages）并折算成画像增量。

    游标写进 app_settings：没有它，同一条消息会被反复当成新证据，score 单调
    虚高，防漂移就废了。
    """
    conn = _conn()
    try:
        cursors = _read_cursor(conn)
        texts: list[str] = []
        for table in _USER_MSG_TABLES:
            got, cursors[table] = _collect(conn, table, cursors.get(table) or {}, limit)
            texts.extend(got)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES (?,?,?)",
                (_CURSOR_KEY, json.dumps(cursors, ensure_ascii=False), _now()),
            )
            conn.commit()
        except sqlite3.Error as e:
            # 游标写不回去只影响「下次是否重复计证据」，不该让本轮学习整体失败
            logger.warning("写画像游标失败，下次可能重复计入同一批消息: %s", e)
    finally:
        conn.close()
    summary = observe(texts, now=now)
    summary["collected"] = len(texts)
    return summary
