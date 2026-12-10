"""知识库 job 的失败 / 退避 / 上限 / 手动重试 —— 队列语义由 store 与 worker 共同钉死。

钉住五件事：
1. 失败一次 attempts+1，status 回到 pending 且留下 last_error；
2. 退避 next_run_at = now + 30s * 2**attempts（attempts 取自增后的值 → 60 / 120s），
   退避期内 next_jobs 取不到它；
3. attempts 达到 max_attempts 时转 failed，finished_at 落库、不再被取到；
4. retry 只对 failed 生效（pending / done 一律 False）；
5. worker 的异常只 fail_job + warning：不认识的 kind 原样留在队列里，主循环不陪葬。
"""
import asyncio
from datetime import datetime, timezone

import pytest

import database as db
from knowledge import embed as kb_embed
from knowledge import store
from knowledge.worker import KBWorker


@pytest.fixture
def kb_db(base_db):
    from db.knowledge_schema import init_knowledge_schema

    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()
    store.reset_flags()
    yield base_db
    store.reset_flags()


def _job(job_id: str) -> dict:
    for row in store.list_jobs(limit=200):
        if row["id"] == job_id:
            return row
    raise AssertionError(f"job 不存在: {job_id}")


def _seconds_until(ts) -> float:
    assert ts, "退避时间没落库"
    when = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return (when - datetime.now(timezone.utc)).total_seconds()


def _ready_doc(text: str = "# 标题\n\n正文段落。\n") -> str:
    return store.create_document(
        source_type="manual", title="t", content=text, content_hash="h",
    )


# ── 1. attempts+1 与 last_error ──────────────────────────────────────────────

def test_failure_increments_attempts_and_keeps_job_pending(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    store.fail_job(jid, "boom")
    job = _job(jid)
    assert job["attempts"] == 1
    assert job["status"] == "pending"
    assert job["last_error"] == "boom"


# ── 2. 指数退避 ──────────────────────────────────────────────────────────────

def test_first_failure_backs_off_sixty_seconds(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    store.fail_job(jid, "boom")
    assert 55 <= _seconds_until(_job(jid)["next_run_at"]) <= 65


def test_second_failure_doubles_the_backoff(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    store.fail_job(jid, "boom")
    store.fail_job(jid, "boom again")
    job = _job(jid)
    assert job["attempts"] == 2
    assert 115 <= _seconds_until(job["next_run_at"]) <= 125


def test_backed_off_job_is_not_dispatched_until_due(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    assert [j["id"] for j in store.next_jobs()] == [jid]
    store.fail_job(jid, "boom")
    assert store.next_jobs() == [], "退避期内不该被再次派发"


# ── 3. 到上限转 failed ───────────────────────────────────────────────────────

def test_reaching_max_attempts_turns_job_failed(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    for _ in range(3):
        store.fail_job(jid, "boom")
    job = _job(jid)
    assert job["attempts"] == 3
    assert job["status"] == "failed"
    assert job["next_run_at"] is None
    assert job["finished_at"] is not None
    assert store.next_jobs() == [], "failed 的 job 不该再被派发"


def test_last_error_is_truncated_not_unbounded(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    store.fail_job(jid, "x" * 2000)
    assert len(_job(jid)["last_error"]) == 500


# ── 4. 手动重试只对 failed 生效 ──────────────────────────────────────────────

def test_retry_does_not_revive_pending_job(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    assert store.retry_job(jid) is False, "全新 pending 不该被重试"
    store.fail_job(jid, "boom")
    assert _job(jid)["status"] == "pending"
    assert store.retry_job(jid) is False, "退避中的 pending 不该被重试"


def test_retry_does_not_revive_finished_job(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    store.finish_job(jid)
    assert store.retry_job(jid) is False
    assert _job(jid)["status"] == "done"


def test_retry_revives_failed_job_and_clears_backoff(kb_db):
    jid = store.enqueue_job("chunk", None, {})
    for _ in range(3):
        store.fail_job(jid, "boom")
    assert _job(jid)["status"] == "failed"

    assert store.retry_job(jid) is True
    job = _job(jid)
    assert job["status"] == "pending"
    assert job["attempts"] == 0
    assert job["next_run_at"] is None
    assert [j["id"] for j in store.next_jobs()] == [jid]


def test_retry_of_unknown_job_is_false(kb_db):
    assert store.retry_job("kj-nope") is False


# ── 5. worker：异常只 fail_job，主循环不陪葬 ─────────────────────────────────

def test_worker_fails_job_whose_document_is_gone(kb_db):
    jid = store.enqueue_job("chunk", "kd-missing", {"doc_id": "kd-missing"})
    result = asyncio.run(KBWorker().run_once())
    assert result == {"done": 0, "failed": 1, "skipped": 0}
    job = _job(jid)
    assert job["attempts"] == 1
    assert job["status"] == "pending"
    assert "文档不存在" in job["last_error"]


def test_worker_leaves_kinds_it_does_not_own_pending(kb_db):
    """不认识的 kind（抽取 / 归一等后续阶段）必须原样留在队列里，不能被误消费。"""
    jid = store.enqueue_job("extract", None, {})
    result = asyncio.run(KBWorker().run_once())
    assert result == {"done": 0, "failed": 0, "skipped": 1}
    job = _job(jid)
    assert job["status"] == "pending"
    assert job["attempts"] == 0


def test_worker_consumes_chunk_job_and_enqueues_embed(kb_db):
    doc_id = _ready_doc()
    jid = store.enqueue_job("chunk", doc_id, {"doc_id": doc_id})
    result = asyncio.run(KBWorker().run_once())
    assert result["done"] == 1

    doc = store.get_document(doc_id)
    assert doc["status"] == "ready"
    assert doc["chunk_count"] >= 1
    assert _job(jid)["status"] == "done"
    assert "embed" in {j["kind"] for j in store.list_jobs(limit=50)}


def test_worker_caps_at_five_jobs_per_tick(kb_db):
    doc_id = _ready_doc()
    for _ in range(8):
        store.enqueue_job("chunk", doc_id, {"doc_id": doc_id})
    result = asyncio.run(KBWorker().run_once())
    assert result["done"] == 5
    left = [j for j in store.list_jobs(limit=100) if j["kind"] == "chunk"]
    assert sum(1 for j in left if j["status"] == "done") == 5
    assert sum(1 for j in left if j["status"] == "pending") == 3


# ── 6. 向量化失败不造伪向量 ──────────────────────────────────────────────────

class FakeEmbed:
    """确定性 embedding：按字符桶出向量（写法同 test_bot_memory_vec.py）。"""

    def __init__(self, dim: int = 16, fail: bool = False):
        self.dim = dim
        self.fail = fail
        self.calls: list[list[str]] = []

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for ch in text:
            vec[ord(ch) % self.dim] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    async def embed(self, texts: list[str]):
        self.calls.append(list(texts))
        if self.fail:
            return None
        return [self._vec(t) for t in texts]


def _doc_with_chunk() -> str:
    doc_id = _ready_doc()
    store.replace_chunks(doc_id, [{
        "ord": 0, "heading": "标题", "content": "正文段落。",
        "char_start": 0, "char_end": 5,
    }])
    return doc_id


def test_embed_job_writes_vectors_when_client_works(kb_db, monkeypatch):
    fake = FakeEmbed()
    monkeypatch.setattr(kb_embed, "resolve_embed_client", lambda: fake)
    doc_id = _doc_with_chunk()
    jid = store.enqueue_job("embed", doc_id, {"doc_id": doc_id})

    result = asyncio.run(KBWorker().run_once())
    assert result["done"] == 1
    assert _job(jid)["status"] == "done"
    assert fake.calls, "worker 该真的调用了 embedding 客户端"
    assert store.list_chunks(doc_id)[0]["has_embedding"] is True


def test_embed_failure_leaves_embedding_null(kb_db, monkeypatch):
    """embed 失败只让切片停在「仅 FTS 可检」，job 本身不重试（否则永远在队列里打转）。"""
    monkeypatch.setattr(kb_embed, "resolve_embed_client", lambda: FakeEmbed(fail=True))
    doc_id = _doc_with_chunk()
    jid = store.enqueue_job("embed", doc_id, {"doc_id": doc_id})

    result = asyncio.run(KBWorker().run_once())
    assert result["done"] == 1
    assert _job(jid)["status"] == "done"
    assert store.list_chunks(doc_id)[0]["has_embedding"] is False


def test_embed_without_model_config_leaves_embedding_null(kb_db, monkeypatch):
    monkeypatch.setattr(kb_embed, "resolve_embed_client", lambda: None)
    doc_id = _doc_with_chunk()
    store.enqueue_job("embed", doc_id, {"doc_id": doc_id})

    assert asyncio.run(KBWorker().run_once())["done"] == 1
    assert store.list_chunks(doc_id)[0]["has_embedding"] is False


# ── 7. 换模型（维度漂移）后旧向量必须作废并重排 ──────────────────────────────

def _first_chunk_id(doc_id: str) -> str:
    return store.list_chunks(doc_id)[0]["id"]


def test_dim_drift_invalidates_old_vectors_and_requeues(kb_db, monkeypatch):
    """旧维度的向量检索召回不到（长度不等），又因 has_embedding=1 不会被重算 —— 必须作废。"""
    monkeypatch.setattr(kb_embed, "resolve_embed_client", lambda: FakeEmbed(dim=16))
    old_doc = _doc_with_chunk()
    asyncio.run(kb_embed.embed_chunks([_first_chunk_id(old_doc)]))
    assert store.list_chunks(old_doc)[0]["has_embedding"] is True

    monkeypatch.setattr(kb_embed, "resolve_embed_client", lambda: FakeEmbed(dim=8))
    new_doc = _doc_with_chunk()
    asyncio.run(kb_embed.embed_chunks([_first_chunk_id(new_doc)]))

    assert store.list_chunks(new_doc)[0]["has_embedding"] is True
    assert store.list_chunks(old_doc)[0]["has_embedding"] is False
    assert any(
        j["kind"] == "embed" and j["doc_id"] == old_doc
        for j in store.list_jobs(limit=100)
    ), "旧文档该被重排向量化"


def test_same_dim_keeps_existing_vectors(kb_db, monkeypatch):
    monkeypatch.setattr(kb_embed, "resolve_embed_client", lambda: FakeEmbed(dim=16))
    old_doc = _doc_with_chunk()
    asyncio.run(kb_embed.embed_chunks([_first_chunk_id(old_doc)]))

    new_doc = _doc_with_chunk()
    asyncio.run(kb_embed.embed_chunks([_first_chunk_id(new_doc)]))

    assert store.list_chunks(old_doc)[0]["has_embedding"] is True
    assert not any(j["doc_id"] == old_doc for j in store.list_jobs(limit=100))


def test_clear_stale_embeddings_only_touches_other_dims(kb_db):
    from agent.memory.vec import pack_vec

    keep_doc = _doc_with_chunk()
    stale_doc = _doc_with_chunk()
    store.set_chunk_embedding(_first_chunk_id(keep_doc), pack_vec([0.1] * 8), "m|x")
    store.set_chunk_embedding(_first_chunk_id(stale_doc), pack_vec([0.1] * 4), "m|y")

    assert store.clear_stale_embeddings(8) == [stale_doc]
    assert store.list_chunks(keep_doc)[0]["has_embedding"] is True
    assert store.list_chunks(stale_doc)[0]["has_embedding"] is False
    # 维度非法时不碰任何数据
    assert store.clear_stale_embeddings(0) == []
    assert store.list_chunks(keep_doc)[0]["has_embedding"] is True
