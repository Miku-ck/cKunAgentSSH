"""入库路由的失败语义：解析失败不留孤儿行/原件，并回 422 + 可读原因。

`_fail_if_unusable` 把 ingest 层产出的 failed 文档清掉再拒绝：
页面/调用方拿到的是失败原因，库里不会躺一条列表与详情都读不到的不可达行，
磁盘上也不留刚落盘的原件目录。
"""
from __future__ import annotations

import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from db.knowledge_schema import init_knowledge_schema
from knowledge import ingest, store
from knowledge.parsers import ParseError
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
    uploads = ingest.uploads_root()
    shutil.rmtree(uploads, ignore_errors=True)
    app = FastAPI()
    app.include_router(knowledge_router, prefix="/api")
    yield TestClient(app)
    shutil.rmtree(uploads, ignore_errors=True)
    store.reset_flags()


def test_upload_parse_failure_returns_422_and_discards_orphan(client):
    res = client.post(
        "/api/knowledge/docs/upload",
        files={"file": ("x.exe", b"MZ\x00", "application/octet-stream")},
    )

    assert res.status_code == 422
    assert "不支持的文件类型" in res.json()["detail"]
    # 行被清掉（不是仅从列表隐藏），原件目录也不留
    assert store.list_documents() == []
    root = ingest.uploads_root()
    assert not root.is_dir() or not any(root.iterdir())


def test_url_parse_failure_returns_422_and_discards_orphan(client, monkeypatch):
    import url_guard

    async def fake_safe(url: str) -> str:
        return "203.0.113.10"

    async def fake_fetch(url: str):
        raise ParseError("页面没有可提取的正文")

    monkeypatch.setattr(url_guard, "assert_safe_url", fake_safe)
    monkeypatch.setattr(ingest, "_fetch_url_text", fake_fetch)

    res = client.post(
        "/api/knowledge/docs/from-url",
        json={"url": "https://example.com/empty"},
    )

    assert res.status_code == 422
    assert "页面没有可提取的正文" in res.json()["detail"]
    assert store.list_documents() == []
