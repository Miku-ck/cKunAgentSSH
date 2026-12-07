"""回归核心：知识库全流程**绝不**写 `memories` 表。

mstore 的 trim_pools / decay_memories / retire_all_unpinned 三条 SQL 都不带 scope
条件 —— 知识库一旦写进 memories，就会被记忆域的周期性淘汰整片误删。所以本用例
跑完「建文档 → 切片 → 写 embedding → 抽取标记 → 检索 → 命中计数 → 审计」全流程，
再核对 memories 行数与 use_count 一字未动。
"""
import database as db
from agent.memory import mstore
from knowledge import kvec, store


def _memories_snapshot() -> tuple:
    conn = db._get_conn()
    try:
        rows = conn.execute(
            "SELECT id, use_count, updated_at FROM memories ORDER BY id"
        ).fetchall()
        return tuple((r["id"], r["use_count"], r["updated_at"]) for r in rows)
    finally:
        conn.close()


def test_knowledge_flow_never_touches_memories(base_db):
    mstore.reset_flags()
    store.reset_flags()

    # 先落一条真实记忆做对照物：知识库流程若误写 memories，use_count 会被抬起来
    mid = mstore.add_memory(
        kind="semantic", content="nginx 监听 8080", source="test_seed"
    )
    assert mid
    before = _memories_snapshot()
    assert len(before) == 1

    doc_id = store.create_document(
        source_type="manual",
        title="运维手册",
        content="nginx 重启用 systemctl restart nginx；日志在 /var/log/nginx",
        content_hash="hash-1",
        byte_size=64,
    )
    assert store.mark_document_status(doc_id, "ready") is True

    cids = store.replace_chunks(doc_id, [
        {"heading": "重启", "content": "nginx 重启用 systemctl restart nginx"},
        {"heading": "日志", "content": "访问日志在 /var/log/nginx/access.log"},
    ])
    assert len(cids) == 2

    blob = kvec.pack_vec([0.1, 0.2, 0.3, 0.4])
    assert store.set_chunk_embedding(cids[0], blob, src="fake-model") is True

    pending = store.list_unextracted_chunks(limit=10)
    assert {c["id"] for c in pending} == set(cids)
    assert store.mark_chunks_extracted([cids[0]]) == 1

    # 关键词路 + 向量路都真实跑一遍（vec 侧表不可用时自动走 Python 扫描兜底）
    fts = store.fts_hits("nginx 重启", limit=10)
    assert cids[0] in {cid for cid, _ in fts}
    vec = store.vec_search(blob, limit=10)
    assert cids[0] in {cid for cid, _ in vec}

    assert store.mark_chunks_hit([cids[0]]) == 1
    store.write_audit("document", doc_id, "create", actor="user", reason="test")

    stats = store.stats()
    assert stats["documents"]["ready"] == 1
    assert stats["chunks"] == {"total": 2, "extracted": 1}
    assert stats["has_embedding"] == 1

    after = _memories_snapshot()
    assert after == before, "知识库流程写动了 memories（行数或 use_count 变了）"
