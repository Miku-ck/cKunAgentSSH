"""知识图谱抽取的成本闸 / 水位闸 / 失败语义（`knowledge/graph_extract.py`）。

守四件事：
1. 每文档批数上限（预算闸）：跑满 10 批就停，剩余批次留 `kb_jobs` 下次接着跑，
   且**不**落 `extracted_at`（否则剩余候选会被水位永久跳过）；
2. `extracted_at` 水位：已抽过的切片不会二次进候选，重复抽取被拦住；
3. `knowledge.extract_llm_enabled` 为假时**一次模型都不调**，切片停在未抽取；
4. 契约违约（idx 越界 / 数量不匹配 / 解析失败）与模型不可用都只 fail_job，
   候选停在 pending 不硬写。

模型调用一律打桩：`_call_llm` 被替换成「按 prompt 里的 idx 回一份合法 JSON」的假实现，
测试全程零网络、零 token。
"""
import json
import re

import pytest

import database as db
from db.settings import set_app_setting
from knowledge import graph_extract, store
from knowledge.candidates import Cand, CandPair, CandidateSet

DOC_ID = "doc-extract"
CHUNK_ID = "chunk-extract"
MODEL_CFG = {
    "id": "cfg-test", "model_id": "test-model", "base_url": "https://your-llm-host/v1",
    "api_key": "not-a-real-key", "max_output_tokens": 1024,
}

_ENT_LINE = re.compile(r"^\[(\d+)\] (.+?)（出现 \d+ 次）代表片段: ")
_PAIR_LINE = re.compile(r"^\[(\d+)\] (.+?) ↔ (.+?)（共现 \d+ 次）$")


@pytest.fixture
def kb(base_db):
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_documents (id, title, source_type, status, visibility) "
            "VALUES (?,?,?,?,?)",
            (DOC_ID, DOC_ID, "manual", "ready", "global"),
        )
        conn.execute(
            "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?,?,?)",
            (CHUNK_ID, DOC_ID, 0, "占位正文，候选内容由测试注入"),
        )
        conn.commit()
    finally:
        conn.close()
    return base_db


def _chain_candidates(n_pairs: int) -> CandidateSet:
    """链式候选：`n_pairs` 个相邻对，每批 20 实体 / 19 对 → 批数 = ceil(n_pairs / 19)。"""
    names = [f"svc{i}.conf" for i in range(n_pairs + 1)]
    ents = tuple(
        Cand(text=n, freq=5, pmi=5.0, entropy=2.0, chunk_ids=(CHUNK_ID,)) for n in names
    )
    pairs = tuple(
        CandPair(a=min(a, b), b=max(a, b), cooc=3, pmi=1.0, chunk_ids=(CHUNK_ID,))
        for a, b in zip(names, names[1:])
    )
    return CandidateSet(entities=ents, pairs=pairs)


def _parse_block(block: str):
    ents: list[str] = []
    pairs: list[tuple[str, str]] = []
    section = ""
    for line in block.splitlines():
        if line.startswith("候选实体:"):
            section = "e"
            continue
        if line.startswith("候选关系对:"):
            section = "p"
            continue
        if section == "e":
            m = _ENT_LINE.match(line)
            if m:
                ents.append(m.group(2))
        elif section == "p":
            m = _PAIR_LINE.match(line)
            if m:
                pairs.append((m.group(2), m.group(3)))
    return ents, pairs


def _legal_payload(block: str) -> str:
    ents, pairs = _parse_block(block)
    idx = {text: i for i, text in enumerate(ents)}
    relations = [
        {"src": idx[a], "dst": idx[b], "type": "依赖", "confidence": 0.8, "evidence_idx": j}
        for j, (a, b) in enumerate(pairs)
        if a in idx and b in idx and idx[a] != idx[b]
    ]
    return json.dumps(
        {
            "entities": [
                {"idx": i, "canonical": t, "type": "config", "aliases": [], "drop": False}
                for i, t in enumerate(ents)
            ],
            "relations": relations,
        },
        ensure_ascii=False,
    )


def _install(monkeypatch, cset: CandidateSet, calls: list):
    monkeypatch.setattr(graph_extract, "extract_candidates", lambda chunks, background=(): cset)

    async def _fake_llm(block: str, model_cfg: dict):
        calls.append(block)
        return _legal_payload(block)

    monkeypatch.setattr(graph_extract, "_call_llm", _fake_llm)


def _chunks_extracted() -> int:
    conn = db._get_conn()
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM kb_chunks WHERE doc_id = ? AND extracted_at IS NOT NULL",
            (DOC_ID,),
        ).fetchone()[0]
    finally:
        conn.close()


def _entity_count() -> int:
    conn = db._get_conn()
    try:
        return conn.execute("SELECT COUNT(*) FROM kb_entities").fetchone()[0]
    finally:
        conn.close()


def _next_job() -> dict:
    jobs = store.next_jobs(limit=5)
    assert jobs, "队列里应当有一条 extract job"
    return jobs[0]


# ── 预算闸 ──


@pytest.mark.asyncio
async def test_batch_cap_stops_at_ten_and_defers_the_rest(kb, monkeypatch):
    calls: list[str] = []
    _install(monkeypatch, _chain_candidates(209), calls)

    result = await graph_extract.extract_document(DOC_ID, model_cfg=MODEL_CFG, enabled=True)

    assert result["batches_total"] == 11
    assert result["batches_run"] == graph_extract.MAX_BATCHES_PER_DOC == 10
    assert result["remaining"] == 1
    assert result["deferred"] is True
    assert len(calls) == 10
    assert result["entities"] == 200
    assert result["relations"] > 0
    # 剩余批次没跑完 → 水位不能落，否则剩下那批候选会被永久跳过
    assert _chunks_extracted() == 0


@pytest.mark.asyncio
async def test_deferred_batches_are_requeued_with_offset(kb, monkeypatch):
    calls: list[str] = []
    _install(monkeypatch, _chain_candidates(209), calls)
    job_id = store.enqueue_job(graph_extract.JOB_EXTRACT, DOC_ID)

    result = await graph_extract.run_extract_job(
        _next_job(), model_cfg=MODEL_CFG, enabled=True
    )
    assert result["deferred"] is True

    done = [j for j in store.list_jobs(limit=10) if j["id"] == job_id]
    assert done and done[0]["status"] == "done"
    pending = store.list_jobs(status="pending", limit=10)
    assert len(pending) == 1
    assert pending[0]["kind"] == graph_extract.JOB_EXTRACT
    payload = json.loads(pending[0]["payload"])
    assert payload["offset"] == 10
    # 续跑必须钉住同一批统计背景（这里库里没有其它已抽取切片，所以是空）
    assert payload["background_ids"] == []
    assert _chunks_extracted() == 0


@pytest.mark.asyncio
async def test_resumed_job_finishes_remaining_batches(kb, monkeypatch):
    calls: list[str] = []
    _install(monkeypatch, _chain_candidates(209), calls)
    store.enqueue_job(graph_extract.JOB_EXTRACT, DOC_ID, {"offset": 10})

    result = await graph_extract.run_extract_job(
        _next_job(), model_cfg=MODEL_CFG, enabled=True
    )
    assert result["batches_run"] == 1
    assert result["remaining"] == 0
    assert result["deferred"] is False
    assert len(calls) == 1
    assert _chunks_extracted() == 1


# ── 水位闸 ──


@pytest.mark.asyncio
async def test_extracted_at_watermark_blocks_second_run(kb, monkeypatch):
    calls: list[str] = []
    _install(monkeypatch, _chain_candidates(1), calls)

    first = await graph_extract.extract_document(DOC_ID, model_cfg=MODEL_CFG, enabled=True)
    assert first["batches_run"] == 1
    assert first["entities"] == 2
    assert _chunks_extracted() == 1

    calls.clear()
    second = await graph_extract.extract_document(DOC_ID, model_cfg=MODEL_CFG, enabled=True)
    assert second["skipped"] == "no_pending_chunks"
    assert second["chunks"] == 0
    assert second["batches_run"] == 0
    assert calls == []
    # 重复抽取不新增实体行（幂等），计数也不翻倍
    assert _entity_count() == 2


@pytest.mark.asyncio
async def test_no_candidates_still_advances_watermark(kb, monkeypatch):
    calls: list[str] = []
    _install(monkeypatch, CandidateSet(entities=(), pairs=()), calls)

    result = await graph_extract.extract_document(DOC_ID, model_cfg=MODEL_CFG, enabled=True)
    assert result["skipped"] == "no_candidates"
    assert calls == []
    # 没有候选也必须落水位，否则同一篇文档每轮都会被重新扫描
    assert _chunks_extracted() == 1


# ── 总开关 ──


@pytest.mark.asyncio
async def test_llm_switch_off_never_calls_the_model(kb, monkeypatch):
    async def _boom(_block: str, _cfg: dict):
        raise AssertionError("extract_llm_enabled 为假时不得调模型")

    monkeypatch.setattr(graph_extract, "extract_candidates", lambda chunks, background=(): _chain_candidates(3))
    monkeypatch.setattr(graph_extract, "_call_llm", _boom)

    result = await graph_extract.extract_document(DOC_ID, model_cfg=MODEL_CFG, enabled=False)
    assert result["skipped"] == "llm_disabled"
    assert result["batches_run"] == 0
    assert _entity_count() == 0
    assert _chunks_extracted() == 0


@pytest.mark.asyncio
async def test_llm_switch_reads_app_settings_and_keeps_job_pending(kb, monkeypatch):
    async def _boom(_block: str, _cfg: dict):
        raise AssertionError("开关关闭时不得调模型")

    monkeypatch.setattr(graph_extract, "extract_candidates", lambda chunks, background=(): _chain_candidates(3))
    monkeypatch.setattr(graph_extract, "_call_llm", _boom)
    assert graph_extract.llm_enabled() is True

    set_app_setting(graph_extract.LLM_ENABLED_KEY, "false")
    assert graph_extract.llm_enabled() is False

    job_id = store.enqueue_job(graph_extract.JOB_EXTRACT, DOC_ID)
    result = await graph_extract.run_extract_job(_next_job(), model_cfg=MODEL_CFG)
    assert result["skipped"] == "llm_disabled"

    # 不结单：开关打开后这条 job 原样重跑，候选一个不丢
    rows = [j for j in store.list_jobs(limit=10) if j["id"] == job_id]
    assert rows[0]["status"] == "pending"
    assert rows[0]["attempts"] == 0
    assert _chunks_extracted() == 0


# ── 失败语义 ──


@pytest.mark.asyncio
async def test_contract_violation_drops_batch_and_bumps_attempts(kb, monkeypatch, caplog):
    import logging

    async def _bad_llm(_block: str, _cfg: dict):
        # 数量对得上，但第二个 idx 越界 → 整批丢弃
        return json.dumps({
            "entities": [
                {"idx": 0, "canonical": "svc0.conf", "type": "config", "aliases": [], "drop": False},
                {"idx": 99, "canonical": "svc1.conf", "type": "config", "aliases": [], "drop": False},
            ],
            "relations": [],
        })

    monkeypatch.setattr(graph_extract, "extract_candidates", lambda chunks, background=(): _chain_candidates(1))
    monkeypatch.setattr(graph_extract, "_call_llm", _bad_llm)
    job_id = store.enqueue_job(graph_extract.JOB_EXTRACT, DOC_ID)

    with caplog.at_level(logging.WARNING, logger="knowledge.graph_extract"):
        result = await graph_extract.run_extract_job(_next_job(), model_cfg=MODEL_CFG)

    assert result["failed"] is True
    assert any("被丢弃" in r.getMessage() for r in caplog.records)
    rows = [j for j in store.list_jobs(limit=10) if j["id"] == job_id]
    assert rows[0]["attempts"] == 1
    assert rows[0]["status"] == "pending"
    assert "idx" in rows[0]["last_error"]
    # 候选停在 pending 不硬写
    assert _entity_count() == 0
    assert _chunks_extracted() == 0


@pytest.mark.asyncio
async def test_entity_count_mismatch_drops_batch(kb, monkeypatch):
    async def _short_llm(_block: str, _cfg: dict):
        return json.dumps({"entities": [], "relations": []})

    monkeypatch.setattr(graph_extract, "extract_candidates", lambda chunks, background=(): _chain_candidates(1))
    monkeypatch.setattr(graph_extract, "_call_llm", _short_llm)

    with pytest.raises(graph_extract.BatchRejected):
        await graph_extract.extract_document(DOC_ID, model_cfg=MODEL_CFG, enabled=True)
    assert _entity_count() == 0


@pytest.mark.asyncio
async def test_llm_unavailable_fails_job_without_writing(kb, monkeypatch):
    async def _dead_llm(_block: str, _cfg: dict):
        return None

    monkeypatch.setattr(graph_extract, "extract_candidates", lambda chunks, background=(): _chain_candidates(1))
    monkeypatch.setattr(graph_extract, "_call_llm", _dead_llm)
    job_id = store.enqueue_job(graph_extract.JOB_EXTRACT, DOC_ID)

    result = await graph_extract.run_extract_job(_next_job(), model_cfg=MODEL_CFG)
    assert result["failed"] is True
    rows = [j for j in store.list_jobs(limit=10) if j["id"] == job_id]
    assert rows[0]["attempts"] == 1
    assert _entity_count() == 0
    assert _chunks_extracted() == 0


# ── 批切分口径 ──


def test_batch_never_exceeds_twenty_entities_and_thirty_pairs():
    batches = graph_extract._build_batches(_chain_candidates(209))
    assert batches
    for batch in batches:
        assert len(batch.entities) <= graph_extract.BATCH_ENTITIES
        assert len(batch.pairs) <= graph_extract.BATCH_PAIRS
        texts = {c.text for c in batch.entities}
        # 候选对的两端必须与对同批，否则模型回的 frontend/dst 落不到本批实体上
        for pair in batch.pairs:
            assert pair.a in texts and pair.b in texts
    assert sum(len(b.pairs) for b in batches) == 209
    assert len({c.text for b in batches for c in b.entities}) == 210


def test_batches_are_deterministic():
    cset = _chain_candidates(40)
    assert graph_extract._build_batches(cset) == graph_extract._build_batches(cset)


# ── 实体类型回落 ──


def _one_entity_batch() -> "graph_extract.Batch":
    return graph_extract.Batch(entities=(_chain_candidates(1).entities[0],), pairs=())


def test_off_domain_type_falls_back_to_concept_and_warns(caplog):
    """模型给了取值域外的 type（或干脆没给）→ 按 concept 落库，但必须留 warning。

    没有这条日志的话，「实体全是 concept」这种坏数据在界面上只表现为「一个色的点」，
    无从排查 —— 回落不能是静默的。
    """
    import logging

    payload = {
        "entities": [
            {"idx": 0, "canonical": "svc0.conf", "type": "technology", "aliases": [], "drop": False},
            {"idx": 1, "canonical": "svc1.conf", "type": "", "aliases": [], "drop": False},
        ],
        "relations": [],
    }
    batch = graph_extract.Batch(
        entities=(_chain_candidates(1).entities[0], _chain_candidates(1).entities[1]), pairs=(),
    )
    with caplog.at_level(logging.WARNING, logger="knowledge.graph_extract"):
        ents, _rels = graph_extract._validate(payload, batch)

    assert [e["type"] for e in ents] == ["concept", "concept"]
    warned = [r.getMessage() for r in caplog.records if "不在取值域" in r.getMessage()]
    assert warned, "取值域外的 type 必须留一条 warning"
    assert "technology" in warned[0] and "<缺 type>" in warned[0]


def test_in_domain_type_is_kept_without_warning(caplog):
    import logging

    payload = {
        "entities": [
            {"idx": 0, "canonical": "svc0.conf", "type": "config", "aliases": [], "drop": False}
        ],
        "relations": [],
    }
    with caplog.at_level(logging.WARNING, logger="knowledge.graph_extract"):
        ents, _rels = graph_extract._validate(payload, _one_entity_batch())

    assert ents[0]["type"] == "config"
    assert not [r for r in caplog.records if "不在取值域" in r.getMessage()]


# ── 统计背景 ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_background_sample_takes_only_extracted_chunks_of_other_docs(kb, monkeypatch):
    """背景只取其它文档**已抽取**的切片：未抽取的将来会自己进正文语料，现在算进去等于数两遍。"""
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_documents (id, title, source_type, status, visibility) "
            "VALUES (?,?,?,?,?)",
            ("doc-bg", "doc-bg", "manual", "ready", "global"),
        )
        conn.execute(
            "INSERT INTO kb_chunks (id, doc_id, ord, content, extracted_at) "
            "VALUES (?,?,?,?, datetime('now'))",
            ("chunk-bg", "doc-bg", 0, "背景正文"),
        )
        conn.execute(
            "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?,?,?)",
            ("chunk-bg-raw", "doc-bg", 1, "尚未抽取的正文"),
        )
        conn.commit()
    finally:
        conn.close()

    captured: dict = {}

    def _spy(chunks, background=()):
        captured["background"] = list(background)
        return CandidateSet(entities=(), pairs=())

    monkeypatch.setattr(graph_extract, "extract_candidates", _spy)

    result = await graph_extract.extract_document(
        DOC_ID, model_cfg=MODEL_CFG, enabled=True
    )
    assert captured["background"] == [("chunk-bg", "背景正文")]
    assert result["background_ids"] == ["chunk-bg"]
    assert result["skipped"] == "no_candidates"


# ── 证据上限与片段定位 ──────────────────────────────────────────────────────

def _seed_pair_chunks(n: int) -> "tuple[str, ...]":
    ids = []
    conn = db._get_conn()
    try:
        for i in range(n):
            cid = f"{CHUNK_ID}-pair-{i}"
            ids.append(cid)
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?,?,?)",
                (cid, DOC_ID, i + 1, "前置说明。" * 40 + f" svc0.conf 与 svc1.conf 协同（第 {i} 片）"),
            )
        conn.commit()
    finally:
        conn.close()
    return tuple(ids)


@pytest.mark.asyncio
async def test_relation_evidence_is_capped_and_centered_on_the_pair(kb, monkeypatch):
    """共现很多片时证据封顶；片段要对准关系两端，而不是切点头 200 字（那里多半没有这两个实体）。"""
    chunk_ids = _seed_pair_chunks(8)
    ents = tuple(
        Cand(text=t, freq=8, pmi=5.0, entropy=2.0, chunk_ids=chunk_ids)
        for t in ("svc0.conf", "svc1.conf")
    )
    pairs = (
        CandPair(a="svc0.conf", b="svc1.conf", cooc=8, pmi=1.0, chunk_ids=chunk_ids),
    )
    calls: list[str] = []
    _install(monkeypatch, CandidateSet(entities=ents, pairs=pairs), calls)

    result = await graph_extract.extract_document(
        DOC_ID, model_cfg=MODEL_CFG, enabled=True
    )
    assert result["relations"] == 1
    assert result["evidence"] == graph_extract.MAX_EVIDENCE_PER_RELATION

    conn = db._get_conn()
    try:
        rows = conn.execute("SELECT snippet FROM kb_relation_evidence").fetchall()
        weight = conn.execute("SELECT weight FROM kb_relations").fetchone()["weight"]
    finally:
        conn.close()
    assert len(rows) == graph_extract.MAX_EVIDENCE_PER_RELATION
    assert all("svc0.conf" in r["snippet"] for r in rows)
    # 权重仍按真实共现次数，不因证据封顶而缩水
    assert weight == 8.0
