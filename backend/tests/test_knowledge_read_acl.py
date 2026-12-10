"""知识库读路径的可见性：7 个曾漏 ACL 的端点必须在 SQL 层裁剪。

漏口清单（都曾是「列表按角色过滤、详情/证据/审计不过滤」）：
- GET /knowledge/docs/{id}/entities、/relations（doc_entities.py）
- GET /knowledge/entities/{id}（详情：mentions / relations / audit）
- GET /knowledge/relations/{id}/evidence
- GET /knowledge/audit
- GET /knowledge/docs/{id}、/knowledge/docs/{id}/context（routes/knowledge.py）

口径：不可见的对象一律按「不存在」处理（详情 / 证据 / 文档回 404，列表类回空），
不给 role 时只放行 global 文档，scope='none' 的角色一个文档都看不到。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from routes.knowledge import router as knowledge_router
from routes.knowledge_graph import router as knowledge_graph_router

ROLE_WHITE = "role-white"
ROLE_NONE = "role-none"

DOC_GLOBAL = "kd-global"
DOC_ROLE = "kd-role"

CHUNK_GLOBAL = "c-global"
CHUNK_ROLE = "c-role"

E_GLOBAL = "ke-global"
E_ROLE = "ke-role"
E_BOTH = "ke-both"

REL_GLOBAL = "kr-global"
REL_ROLE = "kr-role"


@pytest.fixture
def client(db_file):
    conn = db._get_conn()
    try:
        for rid, scope in ((ROLE_WHITE, "whitelist"), (ROLE_NONE, "none")):
            conn.execute(
                "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES (?,?,?)",
                (rid, rid, scope),
            )
        for did, vis in ((DOC_GLOBAL, "global"), (DOC_ROLE, "role")):
            conn.execute(
                "INSERT INTO kb_documents (id, title, source_type, status, visibility, content) "
                "VALUES (?,?, 'manual', 'ready', ?, '正文内容')",
                (did, did, vis),
            )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES (?,?)", (ROLE_WHITE, DOC_ROLE)
        )
        for cid, did in ((CHUNK_GLOBAL, DOC_GLOBAL), (CHUNK_ROLE, DOC_ROLE)):
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, content, char_start, char_end) "
                "VALUES (?,?, 1, 'x', 0, 4)",
                (cid, did),
            )
        for eid, name in ((E_GLOBAL, "全局实体"), (E_ROLE, "白名单实体"), (E_BOTH, "两边都提")):
            conn.execute(
                "INSERT INTO kb_entities (id, name, norm_key, status) VALUES (?,?,?, 'active')",
                (eid, name, name),
            )
        for eid, cid, did in (
            (E_GLOBAL, CHUNK_GLOBAL, DOC_GLOBAL),
            (E_ROLE, CHUNK_ROLE, DOC_ROLE),
            (E_BOTH, CHUNK_GLOBAL, DOC_GLOBAL),
            (E_BOTH, CHUNK_ROLE, DOC_ROLE),
        ):
            conn.execute(
                "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface, offset) "
                "VALUES (?,?,?,?,0)",
                (eid, cid, did, eid),
            )
        for rid, src, dst, cid in (
            (REL_GLOBAL, E_GLOBAL, E_BOTH, CHUNK_GLOBAL),
            (REL_ROLE, E_ROLE, E_BOTH, CHUNK_ROLE),
        ):
            conn.execute(
                "INSERT INTO kb_relations (id, src_id, dst_id, rel_type, weight, status) "
                "VALUES (?,?,?, '依赖', 0.8, 'active')",
                (rid, src, dst),
            )
            conn.execute(
                "INSERT INTO kb_relation_evidence (relation_id, chunk_id, snippet, confidence) "
                "VALUES (?,?, '证据片段', 0.9)",
                (rid, cid),
            )
        for eid in (E_GLOBAL, E_ROLE):
            conn.execute(
                "INSERT INTO kb_audit (entity_type, entity_id, action, actor, reason) "
                "VALUES ('entity', ?, 'UPDATE', 'user', '测试')",
                (eid,),
            )
        conn.commit()
    finally:
        conn.close()
    app = FastAPI()
    app.include_router(knowledge_router, prefix="/api")
    app.include_router(knowledge_graph_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


# ── doc_entities：本文实体 / 本文关系 ────────────────────────────────────────


def test_doc_entities_hide_invisible_document(client):
    assert client.get(f"/api/knowledge/docs/{DOC_ROLE}/entities").json() == {
        "entities": [], "count": 0,
    }
    body = client.get(
        f"/api/knowledge/docs/{DOC_ROLE}/entities", params={"role_id": ROLE_WHITE}
    ).json()
    assert {e["id"] for e in body["entities"]} == {E_ROLE, E_BOTH}
    assert client.get(
        f"/api/knowledge/docs/{DOC_ROLE}/entities", params={"role_id": ROLE_NONE}
    ).json() == {"entities": [], "count": 0}


def test_doc_relations_hide_invisible_document(client):
    assert client.get(f"/api/knowledge/docs/{DOC_ROLE}/relations").json() == {
        "relations": [], "count": 0,
    }
    body = client.get(
        f"/api/knowledge/docs/{DOC_ROLE}/relations", params={"role_id": ROLE_WHITE}
    ).json()
    assert [r["id"] for r in body["relations"]] == [REL_ROLE]


# ── 实体详情 / 关系证据 / 审计 ──────────────────────────────────────────────


def test_entity_detail_is_404_when_entity_has_no_visible_mention(client):
    assert client.get(f"/api/knowledge/entities/{E_ROLE}").status_code == 404
    assert client.get(
        f"/api/knowledge/entities/{E_ROLE}", params={"role_id": ROLE_NONE}
    ).status_code == 404
    assert client.get(
        f"/api/knowledge/entities/{E_ROLE}", params={"role_id": ROLE_WHITE}
    ).status_code == 200


def test_entity_detail_mentions_are_filtered_to_visible_documents(client):
    rows = client.get(f"/api/knowledge/entities/{E_BOTH}").json()["mentions"]
    assert [m["doc_id"] for m in rows] == [DOC_GLOBAL]
    rows = client.get(
        f"/api/knowledge/entities/{E_BOTH}", params={"role_id": ROLE_WHITE}
    ).json()["mentions"]
    assert {m["doc_id"] for m in rows} == {DOC_GLOBAL, DOC_ROLE}


def test_entity_detail_relations_are_filtered_to_visible_evidence(client):
    rows = client.get(f"/api/knowledge/entities/{E_BOTH}").json()["relations"]
    assert [r["id"] for r in rows] == [REL_GLOBAL]


def test_relation_evidence_is_404_when_relation_has_no_visible_evidence(client):
    assert client.get(f"/api/knowledge/relations/{REL_ROLE}/evidence").status_code == 404
    assert client.get(
        f"/api/knowledge/relations/{REL_ROLE}/evidence", params={"role_id": ROLE_NONE}
    ).status_code == 404
    r = client.get(
        f"/api/knowledge/relations/{REL_ROLE}/evidence", params={"role_id": ROLE_WHITE}
    )
    assert r.status_code == 200
    assert r.json()["count"] == 1


def test_audit_drops_rows_of_invisible_entities(client):
    ids = [a["entity_id"] for a in client.get("/api/knowledge/audit").json()["audit"]]
    assert ids == [E_GLOBAL]
    ids = [
        a["entity_id"]
        for a in client.get(
            "/api/knowledge/audit", params={"role_id": ROLE_WHITE}
        ).json()["audit"]
    ]
    assert set(ids) == {E_GLOBAL, E_ROLE}


# ── routes/knowledge.py：文档详情 / 切片上下文 ───────────────────────────────


def test_doc_detail_is_404_when_document_is_invisible(client):
    assert client.get(f"/api/knowledge/docs/{DOC_ROLE}").status_code == 404
    assert client.get(
        f"/api/knowledge/docs/{DOC_ROLE}", params={"role_id": ROLE_NONE}
    ).status_code == 404
    r = client.get(f"/api/knowledge/docs/{DOC_ROLE}", params={"role_id": ROLE_WHITE})
    assert r.status_code == 200
    assert r.json()["content"] == "正文内容"


def test_chunk_context_is_404_when_document_is_invisible(client):
    params = {"chunk_id": CHUNK_ROLE}
    assert client.get(f"/api/knowledge/docs/{DOC_ROLE}/context", params=params).status_code == 404
    r = client.get(
        f"/api/knowledge/docs/{DOC_ROLE}/context",
        params={**params, "role_id": ROLE_WHITE},
    )
    assert r.status_code == 200
    assert r.json()["chunk_id"] == CHUNK_ROLE
