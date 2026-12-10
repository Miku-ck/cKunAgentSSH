"""实体 → 文档导航查询（`GET /knowledge/entities/{entity_id}/docs`）。

钉四件事：
1. 只回「提及该实体且角色可见」的文档，行形状与文档视角的 `documents` 完全一致
   （前端复用同一份 KgDocNode 契约）；
2. 墓碑实体（merged / rejected）与不存在的实体回空列表，不报错 —— 图上驳回态
   节点仍可点，导航不该炸；
3. 文档级可见性照常裁剪：不可见文档不回，`entity_count` 不计墓碑实体；
4. `limit` 由路由层校验（越界 422），模块闸 MAX_ENTITY_DOCS 兜底。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from knowledge import doc_graph
from routes.knowledge_graph import router as knowledge_graph_router

D1 = "kd-ed-1"
D2 = "kd-ed-2"
HIDDEN = "kd-ed-hidden"
E_HP = "ke-ed-hp"
E_GONE = "ke-ed-gone"
E_REJ = "ke-ed-rej"


@pytest.fixture
def seeded(db_file):
    conn = db._get_conn()
    try:
        for did, title, vis in (
            (D1, "HP-2000 高温工况异响排查", "global"),
            (D2, "7月现场维护记录", "global"),
            (HIDDEN, "白名单笔记", "role"),
        ):
            conn.execute(
                "INSERT INTO kb_documents (id, title, source_type, status, visibility) "
                "VALUES (?,?, 'manual', 'ready', ?)",
                (did, title, vis),
            )
        for did in (D1, D2, HIDDEN):
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?, 1, 'x')",
                (f"c-{did}", did),
            )
        for eid, name, status in (
            (E_HP, "HP-2000", "active"),
            (E_GONE, "旧实体", "merged"),
            (E_REJ, "错抽实体", "rejected"),
        ):
            conn.execute(
                "INSERT INTO kb_entities (id, name, norm_key, status) VALUES (?,?,?,?)",
                (eid, name, name.lower(), status),
            )
        # HP-2000 被三篇文档提及（含不可见的白名单笔记）；
        # 旧实体只被 D2 提及 —— D2 的 entity_count 不该把它算进去。
        for eid, did in (
            (E_HP, D1), (E_HP, D2), (E_HP, HIDDEN),
            (E_GONE, D2),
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


def _get(client, entity_id, **params):
    return client.get(f"/api/knowledge/entities/{entity_id}/docs", params=params)


def test_returns_visible_documents_mentioning_the_entity(client):
    r = _get(client, E_HP)
    assert r.status_code == 200
    docs = r.json()["documents"]
    # 白名单笔记整篇不可见（未给 role 只放行 global）
    assert {d["id"] for d in docs} == {D1, D2}
    # 行形状与文档视角一致，前端复用 KgDocNode
    assert set(docs[0].keys()) == {
        "id", "title", "chunk_count", "entity_count", "folder_id", "folder_name", "updated_at",
    }
    assert docs[0]["title"] == "HP-2000 高温工况异响排查"


def test_entity_count_ignores_tombstones(client):
    docs = {d["id"]: d for d in _get(client, E_HP).json()["documents"]}
    # D2 还被 merged 的旧实体提及，但墓碑不计入 entity_count
    assert docs[D2]["entity_count"] == 1


def test_tombstoned_entity_returns_empty_not_error(client):
    for eid in (E_GONE, E_REJ, "ke-ed-missing"):
        r = _get(client, eid)
        assert r.status_code == 200
        assert r.json()["documents"] == []


def test_limit_is_checked_by_route(client):
    assert _get(client, E_HP, limit=100).status_code != 422
    assert _get(client, E_HP, limit=101).status_code == 422
    assert _get(client, E_HP, limit=0).status_code == 422


def test_module_cap_clamps_limit(seeded):
    # 路由 cap 之上模块还有 MAX_ENTITY_DOCS 闸：直调也拿不到超过闸的篇数
    assert doc_graph.MAX_ENTITY_DOCS == 24
    out = doc_graph.entity_docs(E_HP, limit=500)
    assert len(out["documents"]) <= doc_graph.MAX_ENTITY_DOCS


def test_role_whitelist_document_visible_to_its_role(seeded):
    """白名单文档对白名单角色可见：给了 role 且白名单命中时该文档要回。"""
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES ('kr-ed-1', '运维', 'whitelist')"
        )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES ('kr-ed-1', ?)", (HIDDEN,)
        )
        conn.commit()
    finally:
        conn.close()
    docs = {d["id"] for d in doc_graph.entity_docs(E_HP, role_id="kr-ed-1")["documents"]}
    assert HIDDEN in docs
    # 换一个没白名单的角色：fail-closed，白名单文档不可见
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES ('kr-ed-2', '客服', 'whitelist')"
        )
        conn.commit()
    finally:
        conn.close()
    docs2 = {d["id"] for d in doc_graph.entity_docs(E_HP, role_id="kr-ed-2")["documents"]}
    assert HIDDEN not in docs2
