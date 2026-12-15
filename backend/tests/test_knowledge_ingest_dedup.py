"""入库去重：同一份内容只入库一篇，四条来源路径口径一致。

钉住三件事：
1. 内容哈希相同 + 可见性/作者一致 → 直接复用已入库那篇，不再切片、不再投 job；
2. 可见性或作者不同 → 显式拒绝（悄悄建第二篇等于同一份内容出现两个可见范围）；
3. 先建行再解析的路径（上传 / 抓取）撞到重复时，自己刚建的行与原件目录必须清干净，
   不能在库里和磁盘上各留一份孤儿。
"""
from __future__ import annotations

import asyncio
import shutil

import pytest

import database as db
from db.knowledge_schema import init_knowledge_schema
from knowledge import ingest, store

TEXT = "# 部署笔记\n\nnginx 跑在网关层，改完 nginx.conf 必须重启服务。\n"


@pytest.fixture
def kb(base_db):
    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()
    store.reset_flags()
    # 沙箱降级路径下 uploads_root 落在仓库根、跨用例共用：起止各清一次，
    # 否则上一个用例留下的原件会打穿本用例「只剩 1 份」的断言
    uploads = ingest.uploads_root()
    shutil.rmtree(uploads, ignore_errors=True)
    yield base_db
    shutil.rmtree(uploads, ignore_errors=True)
    store.reset_flags()


def _upload_dirs() -> list:
    root = ingest.uploads_root()
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def _job_kinds() -> list:
    return sorted(j["kind"] for j in store.list_jobs(limit=200))


# ── 手动录入 ─────────────────────────────────────────────────────────────────

def test_manual_same_content_reuses_existing_doc(kb):
    first = asyncio.run(ingest.ingest_manual(title="第一篇", content=TEXT))
    second = asyncio.run(ingest.ingest_manual(title="第二篇", content=TEXT))

    assert second["id"] == first["id"]
    assert len(store.list_documents()) == 1
    # 复用那篇 = 不重复切片、不重复投向量/抽取 job
    assert _job_kinds() == ["embed", "extract"]


def test_manual_same_content_different_visibility_is_rejected(kb):
    asyncio.run(ingest.ingest_manual(title="第一篇", content=TEXT))
    with pytest.raises(ingest.IngestError) as e:
        asyncio.run(ingest.ingest_manual(
            title="第二篇", content=TEXT, visibility="private"))
    assert "可见性或作者角色不同" in str(e.value)
    assert len(store.list_documents()) == 1


def test_manual_same_content_different_author_is_rejected(kb):
    asyncio.run(ingest.ingest_manual(title="第一篇", content=TEXT))
    with pytest.raises(ingest.IngestError):
        asyncio.run(ingest.ingest_manual(
            title="第二篇", content=TEXT, author_role_id="role-1"))
    assert len(store.list_documents()) == 1


def test_manual_different_content_still_creates_second_doc(kb):
    asyncio.run(ingest.ingest_manual(title="第一篇", content=TEXT))
    asyncio.run(ingest.ingest_manual(title="第二篇", content=TEXT + "补充一句。\n"))
    assert len(store.list_documents()) == 2


# ── 会话抽取 ─────────────────────────────────────────────────────────────────

def _seed_session() -> None:
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) "
            "VALUES ('cv-1', '部署排查', datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, created_at) "
            "VALUES ('m-1', 'cv-1', 'user', 'nginx 改完配置要重启吗？', datetime('now'))"
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, created_at) "
            "VALUES ('m-2', 'cv-1', 'assistant', '必须重启，否则配置不生效。', datetime('now'))"
        )
        conn.commit()
    finally:
        conn.close()


def test_session_extraction_twice_reuses_existing_doc(kb):
    _seed_session()
    first = asyncio.run(ingest.ingest_from_session(conversation_id="cv-1"))
    second = asyncio.run(ingest.ingest_from_session(conversation_id="cv-1"))

    assert second["id"] == first["id"]
    assert len(store.list_documents()) == 1


# ── 上传 ─────────────────────────────────────────────────────────────────────

def test_upload_same_file_twice_reuses_first_doc_and_cleans_second(kb):
    data = TEXT.encode("utf-8")
    first = asyncio.run(ingest.ingest_upload(
        filename="a.md", mime="text/markdown", data=data))
    second = asyncio.run(ingest.ingest_upload(
        filename="b.md", mime="text/markdown", data=data))

    assert second["id"] == first["id"]
    assert len(store.list_documents()) == 1
    # 第二篇的行与原件目录都必须清掉，只留第一篇的原件
    assert _upload_dirs() == [first["id"]]
    assert (ingest.uploads_root() / first["id"] / "a.md").exists()


def test_upload_same_content_different_visibility_leaves_nothing_behind(kb):
    data = TEXT.encode("utf-8")
    asyncio.run(ingest.ingest_upload(
        filename="a.md", mime="text/markdown", data=data))
    with pytest.raises(ingest.IngestError):
        asyncio.run(ingest.ingest_upload(
            filename="b.md", mime="text/markdown", data=data, visibility="private"))

    assert len(store.list_documents()) == 1
    assert len(_upload_dirs()) == 1


def test_upload_parse_failure_still_leaves_readable_doc(kb):
    doc = asyncio.run(ingest.ingest_upload(
        filename="x.exe", mime="application/octet-stream", data=b"MZ\x00"))
    assert doc["status"] == "failed"
    assert "不支持的文件类型" in doc["error"]


# ── 网页抓取 ─────────────────────────────────────────────────────────────────

def test_url_fetch_of_already_ingested_content_reuses_existing_doc(kb, monkeypatch):
    import url_guard

    async def fake_safe(url: str) -> str:
        return "203.0.113.10"

    async def fake_fetch(url: str):
        return TEXT, url

    monkeypatch.setattr(url_guard, "assert_safe_url", fake_safe)
    monkeypatch.setattr(ingest, "_fetch_url_text", fake_fetch)

    first = asyncio.run(ingest.ingest_from_url(url="https://example.com/a"))
    second = asyncio.run(ingest.ingest_from_url(url="https://example.com/b"))

    assert second["id"] == first["id"]
    assert len(store.list_documents()) == 1


# ── 删除清原件 ───────────────────────────────────────────────────────────────

def test_discard_document_removes_row_and_original_files(kb):
    doc = asyncio.run(ingest.ingest_upload(
        filename="a.md", mime="text/markdown", data=TEXT.encode("utf-8")))
    doc_dir = ingest.uploads_root() / doc["id"]
    assert doc_dir.is_dir()

    assert ingest.discard_document(doc["id"]) is True
    assert not doc_dir.exists()
    assert store.get_document(doc["id"]) is None
    assert ingest.discard_document("kd-nope") is False
