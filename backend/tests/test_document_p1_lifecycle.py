"""P1 文档闭环：预览、生命周期清理、长文档草稿（提纲→分节→合并/续跑）。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

import db as dbpkg
import db._conn as _conn_mod
from agent import document_cleanup, document_draft
from agent.document_store import resolve_document, save_document
from agent.harness.driver import Driver
from agent.intention import compose_intention_result
from agent.intention_lexicon import IntentionLevel, TaskType
from agent.tools import ToolContext
from agent.tools.builtin.document_tools import (
    DocumentDraftCreateTool,
    DocumentDraftFinalizeTool,
    DocumentDraftSectionTool,
    DocumentDraftStatusTool,
    DocumentGenerateTool,
)
from db import document_index
from routes.documents import delete_document, preview_document


@pytest.fixture
def doc_db(tmp_workspace):
    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "documents.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    document_index._reset_memo_for_tests()
    try:
        yield path
    finally:
        dbpkg._close_all_connections()
        if original:
            dbpkg.init_db(original)
        dbpkg._close_all_connections()
        document_index._reset_memo_for_tests()


@pytest.fixture
def doc_env(tmp_path, monkeypatch, doc_db):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    return tmp_path


def test_preview_md_and_office_and_404_after_delete(doc_env):
    ctx = ToolContext(conversation_id="conv-preview")
    gen = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="预览方案", content="# 预览\n正文内容", format="md",
    ))
    doc_id = gen.artifact["id"]
    prev = asyncio.run(preview_document(doc_id))
    assert prev["id"] == doc_id and prev["format"] == "md"
    assert "正文内容" in prev["content"] and prev["truncated"] is False
    assert "path" not in prev

    office = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="表格", content="| 项 | 值 |\n|---|---|\n| A | 1 |", format="xlsx",
    ))
    office_prev = asyncio.run(preview_document(office.artifact["id"]))
    assert office_prev["format"] == "xlsx" and "A" in office_prev["content"]

    # 截断
    short = asyncio.run(preview_document(doc_id, max_chars=1000))
    assert len(short["content"]) <= 1000

    asyncio.run(delete_document(doc_id))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(preview_document(doc_id))
    assert exc.value.status_code == 404


def test_cleanup_retention_count_and_size(doc_env):
    directory = doc_env
    m1 = save_document(title="旧文档", content="a" * 100, fmt="md")
    m2 = save_document(title="中文档", content="b" * 100, fmt="md")
    m3 = save_document(title="新文档", content="c" * 100, fmt="md")
    m1["created_at"], m2["created_at"], m3["created_at"] = 100, 90000, 100000
    for meta in (m1, m2, m3):
        document_index.record_document(meta, conversation_id="c-clean")

    # 过期清理：m1 超过 1 天，m2/m3 保留
    out = document_cleanup.cleanup_documents(now=100500, retention_days=1, max_count=10)
    assert m1["id"] in out["deleted_ids"]
    assert resolve_document(m1["id"]) is None
    assert document_index.get_document(m1["id"])["deleted_at"] > 0
    assert resolve_document(m2["id"]) is not None
    assert resolve_document(m3["id"]) is not None

    # 数量配额：只保留最新 1 份
    out2 = document_cleanup.cleanup_documents(now=100600, retention_days=10, max_count=1)
    assert out2["deleted_ids"] == [m2["id"]]
    assert resolve_document(m3["id"]) is not None

    # 容量配额：再生成一份较大的文档，旧文档被清掉
    m4 = save_document(title="大文档", content="d" * 500, fmt="md")
    m4["created_at"] = 100700
    document_index.record_document(m4, conversation_id="c-clean")
    out3 = document_cleanup.cleanup_documents(
        now=100800, retention_days=10, max_count=10, max_total_bytes=550,
    )
    assert m3["id"] in out3["deleted_ids"]
    assert resolve_document(m4["id"]) is not None
    assert not list(directory.glob(f"{m3['id']}__*"))


def test_draft_flow_and_resume(doc_env):
    ctx = ToolContext(conversation_id="conv-draft", agent_run_id="run-draft")
    created = asyncio.run(DocumentDraftCreateTool().execute(
        ctx, title="长方案", outline=["概览", "预算"], format="md",
    ))
    assert created.success is True and "草稿已创建" in created.output
    draft = document_draft.latest_draft_for_conversation("conv-draft")
    assert draft is not None
    draft_id = draft["id"]

    sec1 = asyncio.run(DocumentDraftSectionTool().execute(
        ctx, section_index=1, content="第一版概览",
    ))
    assert sec1.success is True
    # 同节重复写入覆盖（幂等续跑）
    sec1b = asyncio.run(DocumentDraftSectionTool().execute(
        ctx, draft_id=draft_id, section_index=1, content="修正后的概览",
    ))
    assert sec1b.success is True

    # 缺节时合并失败，草稿保留
    failed = asyncio.run(DocumentDraftFinalizeTool().execute(ctx))
    assert failed.success is False and "第2节" in failed.error
    assert document_draft.get_draft(draft_id) is not None

    status = asyncio.run(DocumentDraftStatusTool().execute(ctx))
    assert status.success is True and "待撰写" in status.output

    # 续跑：换一个 ToolContext 仍能按会话找到草稿并补写
    ctx2 = ToolContext(conversation_id="conv-draft")
    sec2 = asyncio.run(DocumentDraftSectionTool().execute(
        ctx2, section_index=2, content="预算 1000 元",
    ))
    assert sec2.success is True
    done = asyncio.run(DocumentDraftFinalizeTool().execute(ctx2))
    assert done.success is True, done.error
    assert done.artifact is not None and "path" not in done.artifact
    assert done.artifact["title"] == "长方案"
    row = document_index.get_document(done.artifact["id"])
    assert row is not None and row["conversation_id"] == "conv-draft"
    path, _ = resolve_document(done.artifact["id"])
    text = path.read_text(encoding="utf-8")
    assert "# 长方案" in text and "## 概览" in text and "修正后的概览" in text
    assert "## 预算" in text and "预算 1000 元" in text
    assert document_draft.get_draft(draft_id) is None


def test_draft_validation_and_driver_gating(doc_env):
    ctx = ToolContext(conversation_id="conv-bad")
    bad = asyncio.run(DocumentDraftCreateTool().execute(ctx, title="", outline=["a"]))
    assert bad.success is False
    bad2 = asyncio.run(DocumentDraftCreateTool().execute(ctx, title="x", outline=[]))
    assert bad2.success is False
    bad3 = asyncio.run(DocumentDraftSectionTool().execute(ctx, section_index=1, content="a"))
    assert bad3.success is False

    schema = [
        {"type": "function", "function": {"name": "document_generate"}},
        {"type": "function", "function": {"name": "document_draft_create"}},
        {"type": "function", "function": {"name": "document_draft_section"}},
        {"type": "function", "function": {"name": "document_draft_finalize"}},
    ]
    gen = compose_intention_result(
        level=IntentionLevel.SIMPLE, task_type=TaskType.QUERY,
        is_change=False, confidence=0.8, document_intent=True, document_type="md",
    )
    names = {
        ((s.get("function") or {}).get("name") or "")
        for s in Driver._filter_tools_by_intention(None, schema, gen)
    }
    assert "document_draft_create" in names and "document_draft_section" in names
    assert "document_draft_finalize" in names

    plain = compose_intention_result(
        level=IntentionLevel.TRIVIAL, task_type=TaskType.QUERY,
        is_change=False, confidence=0.8,
    )
    plain_names = {
        ((s.get("function") or {}).get("name") or "")
        for s in Driver._filter_tools_by_intention(None, schema, plain)
    }
    assert "document_generate" not in plain_names
    assert "document_draft_create" not in plain_names
    assert "document_draft_finalize" not in plain_names
