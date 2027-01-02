"""文档结构校验（document_validate）回归测试：纯函数 + 工具/草稿落盘前拦截。"""
from __future__ import annotations

import asyncio

from agent.document_validate import validate_document
from agent.tools import ToolContext
from agent.tools.builtin.document_tools import (
    DocumentDraftCreateTool,
    DocumentDraftFinalizeTool,
    DocumentDraftSectionTool,
    DocumentGenerateTool,
    DocumentUpdateTool,
)


def test_validate_ok_and_structured_dict():
    result = validate_document(title="巡检报告", content="# 标题\n正文", fmt="md")
    assert result.ok is True and result.errors == []
    payload = result.to_dict()
    assert payload["ok"] is True and payload["issues"] == []


def test_validate_collects_errors_for_bad_inputs():
    bad_fmt = validate_document(title="t", content="c", fmt="exe")
    assert bad_fmt.ok is False
    assert bad_fmt.errors[0].code == "invalid_format"
    assert "Markdown" in bad_fmt.error_message

    empty = validate_document(title="", content="  ", fmt="md")
    codes = {item.code for item in empty.errors}
    assert {"empty_title", "empty_content"} <= codes

    too_long = validate_document(title="t", content="x" * 20, fmt="md", max_chars=10)
    assert too_long.ok is False and too_long.errors[0].code == "content_too_long"

    bad_title = validate_document(title="标题\x00", content="正文", fmt="txt")
    assert any(item.code == "title_invalid_chars" for item in bad_title.errors)


def test_validate_code_fence_balance_rules():
    unbalanced = "正文\n```python\nprint(1)"
    md = validate_document(title="t", content=unbalanced, fmt="md")
    assert md.ok is False and md.errors[0].code == "unbalanced_code_fence"

    docx = validate_document(title="t", content=unbalanced, fmt="docx")
    assert docx.ok is True
    assert len(docx.warnings) == 1 and docx.warnings[0].code == "unbalanced_code_fence"

    balanced = validate_document(title="t", content="```\ncode\n```", fmt="md")
    assert balanced.ok is True


def test_generate_tool_surfaces_validation_error(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    res = asyncio.run(DocumentGenerateTool().execute(
        ToolContext(), title="报告", content="正文\n```\n未闭合", format="md",
    ))
    assert res.success is False
    assert "代码块围栏" in res.error


def test_update_tool_surfaces_validation_error(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    ctx = ToolContext(conversation_id="conv-validate")
    gen = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="方案", content="# 方案\n正文", format="md",
    ))
    assert gen.success is True
    bad = asyncio.run(DocumentUpdateTool().execute(
        ctx, document_id=gen.artifact["id"], content="正文\n```\n未闭合",
    ))
    assert bad.success is False and "代码块围栏" in bad.error


def test_draft_finalize_runs_validation_and_keeps_draft(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    ctx = ToolContext(conversation_id="conv-draft-validate")
    created = asyncio.run(DocumentDraftCreateTool().execute(
        ctx, title="长方案", outline=["概览"], format="md",
    ))
    assert created.success is True
    sec = asyncio.run(DocumentDraftSectionTool().execute(
        ctx, section_index=1, content="正文\n```\n未闭合",
    ))
    assert sec.success is True
    final = asyncio.run(DocumentDraftFinalizeTool().execute(ctx))
    assert final.success is False
    assert "代码块围栏" in final.error
