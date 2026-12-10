"""实体详情的证据列表要带文档标题（`GET /knowledge/entities/{id}` 的 mentions）。

钉三件事：
1. mentions 里带 `doc_title`，值等于 `kb_documents.title` —— 证据行给人看的是「哪篇笔记」，
   不是 `kd-xxxx` 这种内部 id；
2. `kb_mentions.doc_id` 指向已不存在的文档（LEFT JOIN 落空）时 `doc_title` 为 None，
   前端回落到 doc_id，不整条报错；
3. 老数据 `doc_id` 为空串时同样 None，且行本身照常返回（不能被 JOIN 吃掉）。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from routes.knowledge_graph import router as knowledge_graph_router

DOC = "kd-title-1"
EID = "ke-with-mentions"


@pytest.fixture
def client(db_file):
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_documents (id, title, source_type, status) "
            "VALUES (?,?, 'manual', 'ready')",
            (DOC, "北极星项目复盘"),
        )
        for cid in ("c1", "c2"):
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?, 1, 'x')",
                (cid, DOC),
            )
        conn.execute(
            "INSERT INTO kb_entities (id, name, norm_key, status) VALUES (?,?,?, 'active')",
            (EID, "Kubernetes", "kubernetes"),
        )
        # c1 正常；c2 的 doc_id 指向已删除文档；再补一条 doc_id 为空串的老数据
        conn.execute(
            "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface) VALUES (?,?,?,?)",
            (EID, "c1", DOC, "Kubernetes"),
        )
        conn.execute(
            "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface) VALUES (?,?,?,?)",
            (EID, "c2", "kd-deleted", "K8s"),
        )
        # 老数据 / 手工写入：add_mentions 在缺 doc_id 时写空串
        conn.execute(
            "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface) VALUES (?,?,?,?)",
            (EID, "c1", "", "k8s"),
        )
        conn.commit()
    finally:
        conn.close()
    app = FastAPI()
    app.include_router(knowledge_graph_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _mentions(client):
    r = client.get(f"/api/knowledge/entities/{EID}")
    assert r.status_code == 200
    return r.json()["mentions"]


def test_mentions_carry_document_title(client):
    rows = _mentions(client)
    titled = [m for m in rows if m["chunk_id"] == "c1"]
    assert titled and titled[0]["doc_title"] == "北极星项目复盘"
    assert titled[0]["doc_id"] == DOC


def test_missing_document_yields_null_title_not_an_error(client):
    rows = _mentions(client)
    orphan = [m for m in rows if m["chunk_id"] == "c2"]
    assert orphan, "LEFT JOIN 落空也不能把这条证据吃掉"
    assert orphan[0]["doc_title"] is None
    assert orphan[0]["doc_id"] == "kd-deleted"


def test_empty_doc_id_still_returns_the_row(client):
    rows = _mentions(client)
    blank = [m for m in rows if m["surface"] == "k8s"]
    assert blank, "doc_id 为空串的 mention 不能被 JOIN 吃掉"
    assert blank[0]["doc_id"] == ""
    assert blank[0]["doc_title"] is None
