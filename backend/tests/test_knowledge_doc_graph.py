"""文档视角子图（`GET /knowledge/graph/docs`）。

钉五件事：
1. 边只在「两篇文档共现实体」时出现，`shared_entities` 是共现实体数；
2. 墓碑实体（merged / rejected）不参与共现，也不计入 `entity_count`；
3. 文档级可见性照常裁剪：不可见文档既不进节点，它的共现边也不回；
4. `min_shared` 是 HAVING 门槛，`limit` 由路由层校验（越界 422）；
5. 共现对超上限时 `truncated=True`，不静默丢。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from knowledge import doc_graph
from routes.knowledge_graph import router as knowledge_graph_router

D1 = "kd-dg-1"
D2 = "kd-dg-2"
D3 = "kd-dg-3"
HIDDEN = "kd-dg-hidden"
E_K8S = "ke-dg-k8s"
E_PG = "ke-dg-pg"
E_GONE = "ke-dg-gone"


@pytest.fixture
def seeded(db_file):
    conn = db._get_conn()
    try:
        for did, title, vis in (
            (D1, "北极星复盘", "global"),
            (D2, "部署手册", "global"),
            (D3, "无关笔记", "global"),
            (HIDDEN, "白名单笔记", "role"),
        ):
            conn.execute(
                "INSERT INTO kb_documents (id, title, source_type, status, visibility) "
                "VALUES (?,?, 'manual', 'ready', ?)",
                (did, title, vis),
            )
        for did in (D1, D2, D3, HIDDEN):
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?, 1, 'x')",
                (f"c-{did}", did),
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
        # D1-D2 共现 k8s + pg（2 个）；D1-D3 只靠 merged 实体共现（不该成边）；
        # HIDDEN 里有 k8s，但它整篇不可见，边与节点都要被裁掉。
        for eid, did in (
            (E_K8S, D1), (E_K8S, D2),
            (E_PG, D1), (E_PG, D2),
            (E_GONE, D1), (E_GONE, D3),
            (E_K8S, HIDDEN),
        ):
            conn.execute(
                "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface) VALUES (?,?,?,?)",
                (eid, f"c-{did}", did, eid),
            )
        conn.commit()
    finally:
        conn.close()
    return db_file


@pytest.fixture
def client(seeded):
    app = FastAPI()
    app.include_router(knowledge_graph_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _get(client, **params):
    return client.get("/api/knowledge/graph/docs", params=params)


def _link(r, a, b):
    for link in r.json()["links"]:
        if {link["src"], link["dst"]} == {a, b}:
            return link
    return None


def test_links_carry_shared_entity_counts(client):
    r = _get(client)
    assert r.status_code == 200
    body = r.json()
    assert {d["id"] for d in body["documents"]} == {D1, D2, D3}
    d12 = _link(r, D1, D2)
    assert d12 is not None
    assert d12["shared_entities"] == 2
    assert set(d12["shared_names"]) == {"Kubernetes", "PostgreSQL"}


def test_tombstoned_entities_do_not_create_links(client):
    r = _get(client)
    # D1-D3 只靠 merged 实体共现 → 不该有边
    assert _link(r, D1, D3) is None


def test_entity_count_ignores_tombstones(client):
    docs = {d["id"]: d for d in _get(client).json()["documents"]}
    assert docs[D1]["entity_count"] == 2  # k8s + pg，merged 不算
    assert docs[D3]["entity_count"] == 0  # 只有 merged 实体


def test_invisible_documents_are_dropped_with_their_links(client):
    r = _get(client)
    ids = {d["id"] for d in r.json()["documents"]}
    assert HIDDEN not in ids
    assert all(HIDDEN not in (link["src"], link["dst"]) for link in r.json()["links"])


def test_min_shared_filters_weak_links(client):
    r = _get(client, min_shared=2)
    assert _link(r, D1, D2) is not None
    assert _link(r, D2, D3) is None


def test_limit_is_checked_by_route(client):
    assert _get(client, limit=400).status_code != 422
    assert _get(client, limit=401).status_code == 422
    assert _get(client, limit=0).status_code == 422
    assert _get(client, min_shared=0).status_code == 422


def test_folder_name_only_comes_with_a_visible_document(seeded):
    """文件夹没有可见性字段：只回「至少有一篇可见文档在其中」的文件夹名。"""
    conn = db._get_conn()
    try:
        conn.execute("INSERT INTO kb_folders (id, name, open, sort_order, created_at, updated_at) "
                     "VALUES ('kf-1', '运维', 1, 0, '2026-01-01', '2026-01-01')")
        conn.execute("INSERT INTO kb_doc_folders (doc_id, folder_id) VALUES (?, 'kf-1')", (D1,))
        conn.commit()
    finally:
        conn.close()
    docs = {d["id"]: d for d in doc_graph.doc_graph()["documents"]}
    assert docs[D1]["folder_id"] == "kf-1"
    assert docs[D1]["folder_name"] == "运维"
    assert docs[D2]["folder_name"] == ""
