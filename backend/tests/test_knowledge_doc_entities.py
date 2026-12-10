"""按文档查实体与实体间关系（笺纸 chip / 统一图点文档节点的数据源）。

钉住四件事：
1. 只回该 doc 的 mention，别的文档不串；
2. 同实体的多种 surface 聚合成一条，长的排前面（正文优先标长写法）；
3. merged / rejected 是墓碑，不回；
4. mention 多的实体排前面；limit 仍是路由层校验，越界 422。

关系端点（/knowledge/docs/{id}/relations）另钉：只回两端都在本文提及过的
active / pending 关系，任一端墓碑或关系被驳回的都不回。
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
                "INSERT INTO kb_documents (id, title, source_type, status) "
                "VALUES (?,?, 'manual', 'ready')",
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


@pytest.fixture
def relations(db_file):
    """关系数据：k8s—pg 在文内（active）；带墓碑端、驳回、文外三种坏边各一条。"""
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_entities (id, name, norm_key, status) VALUES "
            "('ke-out', '文外实体', '文外实体', 'active')"
        )
        for rid, src, dst, rel, status in (
            ("kr-1", E_K8S, E_PG, "依赖", "active"),      # 两端都在 DOC → 回
            ("kr-2", E_K8S, E_PG, "集成", "rejected"),    # 关系被驳回 → 不回
            ("kr-3", E_K8S, E_GONE, "依赖", "active"),    # 一端是墓碑实体 → 不回
            ("kr-4", E_K8S, "ke-out", "依赖", "active"),  # 一端不在本文提及 → 不回
        ):
            conn.execute(
                "INSERT INTO kb_relations (id, src_id, dst_id, rel_type, weight, status) "
                "VALUES (?,?,?,?,?,?)",
                (rid, src, dst, rel, 0.8, status),
            )
        conn.commit()
    finally:
        conn.close()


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


# ── /knowledge/docs/{id}/relations ──────────────────────────────────────────


def _rel_get(client, doc_id=DOC, **params):
    return client.get(f"/api/knowledge/docs/{doc_id}/relations", params=params)


def test_doc_relations_only_between_entities_of_this_doc(client, relations):
    r = _rel_get(client)
    assert r.status_code == 200
    body = r.json()
    assert [rel["id"] for rel in body["relations"]] == ["kr-1"]
    assert body["relations"][0]["rel_type"] == "依赖"
    assert body["count"] == 1


def test_doc_relations_row_shape_matches_kg_relation(client, relations):
    row = _rel_get(client).json()["relations"][0]
    assert set(row.keys()) == {
        "id", "src_id", "dst_id", "rel_type", "weight", "confidence", "evidence_count", "status",
    }


def test_doc_relations_skip_rejected_tombstoned_and_off_doc(client, relations):
    ids = [rel["id"] for rel in _rel_get(client).json()["relations"]]
    for bad in ("kr-2", "kr-3", "kr-4"):
        assert bad not in ids


def test_doc_relations_limit_checked_by_route(client, relations):
    assert _rel_get(client, limit=500).status_code != 422
    assert _rel_get(client, limit=501).status_code == 422
    assert _rel_get(client, limit=0).status_code == 422
