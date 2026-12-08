"""按文档查实体（笺纸内联 chip 的数据源）。

钉住四件事：
1. 只回该 doc 的 mention，别的文档不串；
2. 同实体的多种 surface 聚合成一条，长的排前面（正文优先标长写法）；
3. merged / rejected 是墓碑，不回；
4. mention 多的实体排前面；limit 仍是路由层校验，越界 422。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from routes.knowledge_graph import router as knowledge_graph_router

DOC = "kd-doc-1"
OTHER = "kd-doc-2"
E_K8S = "ke-k8s"
E_PG = "ke-pg"
E_GONE = "ke-gone"


@pytest.fixture
def client(db_file):
    conn = db._get_conn()
    try:
        for did in (DOC, OTHER):
            conn.execute(
                "INSERT INTO kb_documents (id, title, source_type) VALUES (?,?, 'manual')",
                (did, did),
            )
        for cid, did in (("c1", DOC), ("c2", DOC), ("c3", OTHER)):
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?, 1, 'x')",
                (cid, did),
            )
        for eid, name, status in (
            (E_K8S, "Kubernetes", "active"),
            (E_PG, "PostgreSQL", "active"),
            (E_GONE, "旧实体", "merged"),
        ):
            conn.execute(
                "INSERT INTO kb_entities (id, name, norm_key, status) VALUES (?,?,?,?)",
                (eid, name, name.lower(), status),
            )
        for eid, cid, surface in (
            (E_K8S, "c1", "Kubernetes"),
            (E_K8S, "c1", "K8s"),          # 同块不同写法
            (E_K8S, "c2", "Kubernetes"),   # 跨块重复写法
            (E_PG, "c1", "PostgreSQL"),
            (E_GONE, "c1", "旧实体"),
            (E_K8S, "c3", "Kubernetes"),   # 别的文档也提它，但不应串进 DOC
        ):
            conn.execute(
                "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface) VALUES (?,?,?,?)",
                (eid, cid, DOC if cid != "c3" else OTHER, surface),
            )
        conn.commit()
    finally:
        conn.close()
    app = FastAPI()
    app.include_router(knowledge_graph_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _get(client, doc_id=DOC, **params):
    return client.get(f"/api/knowledge/docs/{doc_id}/entities", params=params)


def test_returns_only_entities_mentioned_in_this_doc(client):
    r = _get(client)
    assert r.status_code == 200
    ids = [e["id"] for e in r.json()["entities"]]
    assert ids == [E_K8S, E_PG]
    assert r.json()["count"] == 2


def test_surfaces_are_grouped_and_longest_first(client):
    r = _get(client)
    k8s = next(e for e in r.json()["entities"] if e["id"] == E_K8S)
    assert k8s["surfaces"] == ["Kubernetes", "K8s"]
    assert k8s["name"] == "Kubernetes"
    assert k8s["type"] == "concept"


def test_tombstoned_entities_are_not_returned(client):
    assert E_GONE not in [e["id"] for e in _get(client).json()["entities"]]


def test_more_mentioned_entity_comes_first(client):
    r = _get(client)
    assert [e["id"] for e in r.json()["entities"]][0] == E_K8S


def test_doc_without_mentions_returns_empty(client):
    r = _get(client, "kd-missing")
    assert r.status_code == 200
    assert r.json() == {"entities": [], "count": 0}


def test_limit_is_checked_by_route(client):
    assert _get(client, limit=500).status_code != 422
    assert _get(client, limit=501).status_code == 422
    assert _get(client, limit=0).status_code == 422
