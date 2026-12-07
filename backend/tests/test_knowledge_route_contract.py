"""知识库路由的跨端契约：列表字段集与图谱抽取 job 的入队。

两个曾真实漏掉的缺陷：
1. `KnowledgeDocRow` 前端声明了 has_embedding_count / author_role_name，
   但 GET /knowledge/docs 的投影只给了 mime/lang/byte_size/created_by —— 列表页
   的「已向量化 N」只能读到 undefined。列表与详情的字段集必须一致。
2. extract job 只有链式续投与处理器注册，没有任何初始入队点，导致图谱恒空。
   入库 / 改正文 / reindex 最终都汇聚到 chunk_into_document，在那里投一次即可。
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from db.knowledge_schema import init_knowledge_schema
from knowledge import ingest, store
from routes.knowledge import router as knowledge_router


@pytest.fixture
def client(base_db):
    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()
    store.reset_flags()
    app = FastAPI()
    app.include_router(knowledge_router, prefix="/api")
    return TestClient(app)


def _created_doc(client):
    return client.post("/api/knowledge/docs", json={
        "title": "智能体记忆",
        "content": "# 智能体记忆\n\n## 衰减\n\n记忆会衰减，pinned 项不会。\n",
        "visibility": "global",
        "author_role_id": "",
    }).json()


# ── 1. 列表 / 详情字段集一致 ────────────────────────────────────────────────

def test_list_carries_the_same_contract_fields_as_detail(client):
    doc = _created_doc(client)
    items = client.get("/api/knowledge/docs").json()["items"]
    assert len(items) == 1
    row, detail = items[0], client.get(f"/api/knowledge/docs/{doc['id']}").json()
    for field in ("has_embedding_count", "author_role_name"):
        assert field in row, f"列表缺字段 {field}"
        assert field in detail, f"详情缺字段 {field}"
        assert row[field] == detail[field]


def test_list_reports_zero_embedding_count_before_vectorization(client):
    _created_doc(client)
    row = client.get("/api/knowledge/docs").json()["items"][0]
    assert row["has_embedding_count"] == 0


def test_list_embedding_count_follows_chunks(client):
    doc = _created_doc(client)
    chunks = store.list_chunks(doc["id"])
    assert chunks, "文档该切出切片"
    conn = db._get_conn()
    try:
        conn.execute(
            "UPDATE kb_chunks SET embedding = ? WHERE id = ?",
            (b"fake", chunks[0]["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    row = client.get("/api/knowledge/docs").json()["items"][0]
    assert row["has_embedding_count"] == 1


# ── 2. extract job 入队 ─────────────────────────────────────────────────────

def _kinds():
    return [j["kind"] for j in store.list_jobs(limit=100)]


def test_manual_ingest_enqueues_extract(client):
    _created_doc(client)
    assert _kinds().count("extract") == 1


def test_reindex_job_eventually_produces_extract(base_db):
    """reindex 路由只投 reindex job；重切片在 worker 里做，extract 由它派生。"""
    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()
    store.reset_flags()
    doc_id = store.create_document(
        source_type="manual", title="t", content="# 标题\n\n正文。\n",
        content_hash="h")
    ingest.chunk_into_document(doc_id, "# 标题\n\n正文。\n")
    assert _kinds().count("extract") == 1
    store.enqueue_job("reindex", doc_id, {"doc_id": doc_id})
    ingest.rechunk_document(doc_id)  # worker 的 _handle_reindex 做的事
    assert _kinds().count("extract") == 2


def test_chunk_into_document_is_the_single_enqueue_point(base_db):
    """改正文 / chunk job / reindex 都走这个函数，入队只写一处。"""
    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()
    store.reset_flags()
    doc_id = store.create_document(
        source_type="manual", title="t", content="# 标题\n\n正文。\n", content_hash="h")
    ingest.chunk_into_document(doc_id, "# 标题\n\n正文。\n")
    assert _kinds().count("extract") == 1
    ingest.rechunk_document(doc_id)
    assert _kinds().count("extract") == 2
    assert store.list_chunks(doc_id), "重切片后切片仍在"
