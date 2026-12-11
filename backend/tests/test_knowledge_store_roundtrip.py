"""知识库存储层读写往返：文档 / 切片 / 队列 / 审计。

队列部分是重点：fail_job 必须真的退避（next_run_at 推到未来，next_jobs 取不到），
到 max_attempts 必须转 failed 且不再可执行，retry_job 只对 failed 生效。
"""
import database as db
from knowledge import store


def _raw(sql: str, params: tuple = ()) -> list:
    conn = db._get_conn()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _new_doc(title: str = "手册", **kw) -> str:
    return store.create_document(
        source_type="manual", title=title, content="正文内容", **kw
    )


def test_document_crud_roundtrip(base_db):
    store.reset_flags()
    doc_id = _new_doc(content_hash="h-1")

    doc = store.get_document(doc_id)
    assert doc["title"] == "手册"
    assert doc["status"] == "pending"
    assert doc["visibility"] == "global"

    # update_document 只认白名单列，未知列忽略而不是拼进 SQL
    assert store.update_document(doc_id, title="新标题", bogus_col="x") is True
    assert store.get_document(doc_id)["title"] == "新标题"
    assert store.update_document(doc_id, bogus_col="x") is False

    # summary（写作页头部导读）也在白名单内：曾漏列导致保存被静默丢弃
    assert store.update_document(doc_id, summary="一句话导读") is True
    assert store.get_document(doc_id)["summary"] == "一句话导读"
    assert store.list_documents()[0]["summary"] == "一句话导读"

    assert store.mark_document_status(doc_id, "ready") is True
    assert store.get_document(doc_id)["status"] == "ready"

    assert store.find_document_by_hash("h-1")["id"] == doc_id
    assert store.find_document_by_hash("") is None
    assert store.find_document_by_hash("nope") is None

    assert [d["id"] for d in store.list_documents()] == [doc_id]
    assert store.list_documents(status="pending") == []
    assert [d["id"] for d in store.list_documents(status="ready")] == [doc_id]
    assert [d["id"] for d in store.list_documents(q="新标题")] == [doc_id]
    assert store.list_documents(q="查无此词") == []
    # 列表不回 content 原文（列表页用不上，原文走 get_document）
    assert "content" not in store.list_documents()[0]

    assert store.delete_document(doc_id) is True
    assert store.get_document(doc_id) is None
    assert store.delete_document(doc_id) is False


def test_list_documents_filters_by_role_grant(base_db):
    store.reset_flags()
    granted = _new_doc(title="授权文档")
    other = _new_doc(title="无关文档")
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles (id, name) VALUES (?, ?)", ("role-1", "运维人格")
        )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES (?, ?)",
            ("role-1", granted),
        )
        conn.commit()
    finally:
        conn.close()

    ids = [d["id"] for d in store.list_documents(role_id="role-1")]
    assert ids == [granted]
    assert other not in ids


def test_replace_chunks_replaces_and_cascades_on_delete(base_db):
    store.reset_flags()
    doc_id = _new_doc()

    first = store.replace_chunks(doc_id, [
        {"heading": "A", "content": "第一条内容"},
        {"heading": "B", "content": "第二条内容"},
    ])
    assert len(first) == 2
    assert store.get_document(doc_id)["chunk_count"] == 2

    rows = store.list_chunks(doc_id)
    assert [r["heading"] for r in rows] == ["A", "B"]
    assert all(r["has_embedding"] is False for r in rows)
    # token_est 缺省按 estimate_tokens 估出来，而不是恒 0
    assert all(r["token_est"] > 0 for r in rows)

    # 先删后插：旧 id 全部作废
    second = store.replace_chunks(doc_id, [{"heading": "C", "content": "替换后的内容"}])
    assert set(first).isdisjoint(second)
    assert [r["heading"] for r in store.list_chunks(doc_id)] == ["C"]

    # get_chunks 保持入参顺序
    got = store.get_chunks([second[0], first[0]])
    assert [r["id"] for r in got] == [second[0]]
    assert store.get_chunks([]) == []

    # 命中计数落 kb_chunks
    assert store.mark_chunks_hit(second) == 1
    assert store.mark_chunks_hit(second) == 1
    chunk = store.list_chunks(doc_id)[0]
    assert chunk["hit_count"] == 2
    assert chunk["last_hit_at"]

    # 物理删文档 → 切片靠 CASCADE 一起没
    store.delete_document(doc_id)
    assert store.list_chunks(doc_id) == []
    assert _raw("SELECT COUNT(*) n FROM kb_chunks")[0]["n"] == 0
    assert _raw("SELECT COUNT(*) n FROM kb_chunk_fts")[0]["n"] == 0


def test_job_queue_backoff_and_retry(base_db):
    store.reset_flags()
    jid = store.enqueue_job("embed", doc_id="doc-1", payload={"k": 1}, priority=3)

    jobs = store.next_jobs(limit=10)
    assert [j["id"] for j in jobs] == [jid]
    assert jobs[0]["payload"] == '{"k": 1}'

    # 第一次失败：attempts+1，退避到 60s 后，任务仍 pending 但 next_jobs 取不到
    store.fail_job(jid, "boom")
    row = _raw("SELECT * FROM kb_jobs WHERE id = ?", (jid,))[0]
    assert row["attempts"] == 1
    assert row["status"] == "pending"
    assert row["last_error"] == "boom"
    assert row["next_run_at"] > _raw("SELECT datetime('now') AS n")[0]["n"]
    assert row["next_run_at"] <= _raw("SELECT datetime('now', '+60 seconds') AS n")[0]["n"]
    assert store.next_jobs(limit=10) == []

    # 第二次失败：退避翻倍到 120s
    store.fail_job(jid, "boom2")
    row = _raw("SELECT * FROM kb_jobs WHERE id = ?", (jid,))[0]
    assert row["attempts"] == 2
    assert row["status"] == "pending"
    assert row["next_run_at"] > _raw("SELECT datetime('now', '+60 seconds') AS n")[0]["n"]
    assert row["next_run_at"] <= _raw("SELECT datetime('now', '+120 seconds') AS n")[0]["n"]

    # 第三次失败到达 max_attempts：转 failed，退避清空
    store.fail_job(jid, "boom3")
    row = _raw("SELECT * FROM kb_jobs WHERE id = ?", (jid,))[0]
    assert row["attempts"] == 3
    assert row["status"] == "failed"
    assert row["next_run_at"] is None
    assert row["finished_at"]
    assert store.next_jobs(limit=10) == []

    # retry_job 只对 failed 生效
    done_id = store.enqueue_job("extract", doc_id="doc-2")
    assert store.finish_job(done_id) is True
    assert store.retry_job(done_id) is False
    assert store.retry_job(jid) is True
    retried = _raw("SELECT * FROM kb_jobs WHERE id = ?", (jid,))[0]
    assert retried["status"] == "pending"
    assert retried["attempts"] == 0
    assert [j["id"] for j in store.next_jobs(limit=10)] == [jid]

    assert store.fail_job("不存在的 job", "x") is None
    assert [j["id"] for j in store.list_jobs(status="done")] == [done_id]


def test_audit_roundtrip(base_db):
    store.reset_flags()
    store.write_audit(
        "entity", "e-1", "merge", actor="user", old_value="旧名", new_value="新名",
        reason="同义合并",
    )
    store.write_audit("document", "d-1", "delete", actor="system", reason="过期")

    rows = _raw("SELECT * FROM kb_audit ORDER BY id")
    assert [r["action"] for r in rows] == ["merge", "delete"]
    assert rows[0]["entity_type"] == "entity"
    assert rows[0]["entity_id"] == "e-1"
    assert rows[0]["old_value"] == "旧名"
    assert rows[0]["new_value"] == "新名"
    assert rows[0]["reason"] == "同义合并"
    assert rows[1]["actor"] == "system"
    assert rows[0]["created_at"]
