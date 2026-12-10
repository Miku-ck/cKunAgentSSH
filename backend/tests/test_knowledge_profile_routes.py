"""用户画像的 HTTP 读路径：`GET /knowledge/profile`。

曾只有 `PATCH /knowledge/profile/{item_id}`：前端 `knowledgeApi.getProfile()` 一直在调
列表端点，后端没有 → 画像页永远空。钉住：列表包一层 `{items}`（与 roles 同形状）、
kind 过滤、limit 越界 422。
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from routes.knowledge_roles import router as knowledge_roles_router


def _client():
    app = FastAPI()
    app.include_router(knowledge_roles_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _seed() -> None:
    conn = db._get_conn()
    try:
        for i, (kind, key, value, score, pinned) in enumerate((
            ("preference", "pref:detail", "详细", 0.8, 0),
            ("style", "style:length", "简洁", 0.5, 1),
        )):
            conn.execute(
                "INSERT INTO kb_user_profile (id, kind, key, value, score, evidence_count, pinned) "
                "VALUES (?,?,?,?,?,?,?)",
                (f"kp-{i}", kind, key, value, score, 3, pinned),
            )
        conn.commit()
    finally:
        conn.close()


def test_profile_list_returns_items(db_file):
    _seed()
    r = _client().get("/api/knowledge/profile")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 2
    assert [i["key"] for i in body["items"]] == ["style:length", "pref:detail"], "pinned 优先"


def test_profile_list_filters_by_kind(db_file):
    _seed()
    items = _client().get("/api/knowledge/profile", params={"kind": "preference"}).json()["items"]
    assert [i["key"] for i in items] == ["pref:detail"]


def test_profile_list_limit_is_checked_by_route(db_file):
    _seed()
    client = _client()
    assert client.get("/api/knowledge/profile", params={"limit": 500}).status_code == 200
    assert client.get("/api/knowledge/profile", params={"limit": 501}).status_code == 422
    assert client.get("/api/knowledge/profile", params={"limit": 0}).status_code == 422
