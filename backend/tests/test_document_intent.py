"""文档生成意图与交付物工具回归测试。

覆盖：
- 意图识别：默认 Markdown、显式格式、能力询问/否定/导出对话/代码任务排除
- 路由：文档交付直通 react_direct（不走 plan_replan 审批门）
- 工具暴露门控：非文档意图隐藏 document_generate
- 工具与存储：受控目录写入、格式/内容校验、文件名清洗、下载解析与路由
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from agent.document_store import documents_dir, resolve_document, save_document
from agent.harness.driver import Driver
from agent.intention import IntentionResult, classify, compose_intention_result
from agent.intention_lexicon import IntentionLevel, TaskType
from agent.intent_router import ExecutionStrategy, route_task
from agent.tools import ToolContext
from agent.tools.builtin.document_tools import DocumentGenerateTool
from routes.documents import download_document


def test_document_intent_defaults_to_markdown():
    r = classify("帮我生成一份数据库巡检报告")
    assert r.document_intent is True
    assert r.document_type == "md"
    assert "document_generate" in r.guide_prompt
    assert r.to_dict()["document_intent"] is True
    assert r.to_dict()["document_type"] == "md"


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        ("生成一份 PDF 格式的部署方案", "pdf"),
        ("写一个 Word 文档介绍系统架构", "docx"),
        ("整理成 Excel 表格", "xlsx"),
        ("做一份 PPT 汇报材料", "pptx"),
        ("写一份 README 说明", "md"),
        ("输出一份纯文本报告", "txt"),
    ],
)
def test_document_intent_format_detection(task, expected):
    r = classify(task)
    assert r.document_intent is True, task
    assert r.document_type == expected, task


@pytest.mark.parametrize(
    "task",
    [
        "你能生成文档吗？",
        "如何生成 PDF 报告",
        "不要生成文档，只回答问题",
        "把对话导出为文档",
        "写一个 Python 函数计算阶乘",
        "查看一下 /var/log/messages",
        "总结一下日志里的错误",
    ],
)
def test_document_intent_negative_cases(task):
    r = classify(task)
    assert r.document_intent is False, task
    assert r.document_type is None, task


def test_document_intent_defaults_backward_compatible():
    r = IntentionResult(
        level=IntentionLevel.TRIVIAL,
        task_type=TaskType.QUERY,
        reasoning_budget=256,
        allow_planning_phase=False,
        guide_prompt="",
    )
    assert r.document_intent is False
    assert r.document_type is None
    assert r.document_title_hint == ""
    d = r.to_dict()
    assert d["document_intent"] is False and d["document_type"] is None


def test_document_intent_title_hint():
    r = classify("帮我生成《生产环境巡检报告》")
    assert r.document_intent is True
    assert r.document_title_hint == "生产环境巡检报告"


def test_route_document_intent_is_direct_without_plan_approval():
    intention = compose_intention_result(
        level=IntentionLevel.COMPLEX,
        task_type=TaskType.RESEARCH,
        is_change=False,
        confidence=0.9,
        document_intent=True,
        document_type="md",
    )
    decision = route_task(intention, "生成一份复杂架构评审文档")
    assert decision.strategy == ExecutionStrategy.REACT_DIRECT
    assert decision.reason_codes == ["document_deliverable_direct"]


def _schema_names(schema: list[dict]) -> set[str]:
    return {(s.get("function") or {}).get("name", "") for s in schema}


def test_driver_hides_document_tool_without_intent():
    schema = [
        {"type": "function", "function": {"name": "shell_exec"}},
        {"type": "function", "function": {"name": "document_generate"}},
    ]
    plain = compose_intention_result(
        level=IntentionLevel.TRIVIAL, task_type=TaskType.QUERY,
        is_change=False, confidence=0.8,
    )
    filtered = Driver._filter_tools_by_intention(None, schema, plain)
    assert "document_generate" not in _schema_names(filtered)

    doc = compose_intention_result(
        level=IntentionLevel.MODERATE, task_type=TaskType.QUERY,
        is_change=False, confidence=0.8, document_intent=True, document_type="md",
    )
    kept = Driver._filter_tools_by_intention(None, schema, doc)
    assert "document_generate" in _schema_names(kept)


def test_document_tool_writes_controlled_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    tool = DocumentGenerateTool()
    result = asyncio.run(tool.execute(
        ToolContext(), title="巡检报告", content="# 巡检报告\n\n一切正常", format="md",
        filename="../evil",
    ))
    assert result.success is True
    assert result.artifact is not None
    assert result.artifact["format"] == "md"
    assert result.artifact["download_url"] == f"/api/documents/{result.artifact['id']}/download"
    assert "/api/documents/" not in result.output
    assert "下载卡片" in result.output
    assert result.artifact["filename"].endswith(".md")
    assert "/" not in result.artifact["filename"] and ".." not in result.artifact["filename"]
    path = documents_dir() / f"{result.artifact['id']}__{result.artifact['filename']}"
    assert path.is_file()
    assert resolve_document(result.artifact["id"]) is not None


def test_tool_trace_accumulator_keeps_artifact_for_history():
    from agent_trace.compat import ToolTraceAccumulator

    acc = ToolTraceAccumulator()
    artifact = {
        "id": "542e3a6942a8", "title": "杭州三日游方案", "format": "md",
        "filename": "杭州三日游方案.md", "size_bytes": 3955,
        "download_url": "/api/documents/542e3a6942a8/download",
    }
    acc.on_event({
        "type": "tool_call_start", "tool": "document_generate", "args": {},
        "iteration": 0, "tool_call_id": "c1",
    })
    acc.on_event({
        "type": "tool_call_result", "tool": "document_generate", "result": "文档已生成",
        "success": True, "tool_call_id": "c1", "artifact": artifact,
    })
    assert acc.items[0]["artifact"] == artifact


def test_document_tool_rejects_invalid_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    tool = DocumentGenerateTool()
    ctx = ToolContext()
    empty = asyncio.run(tool.execute(ctx, title="报告", content="   "))
    assert empty.success is False
    bad_fmt = asyncio.run(tool.execute(ctx, title="报告", content="正文", format="exe"))
    assert bad_fmt.success is False
    assert "Markdown" in bad_fmt.error
    no_title = asyncio.run(tool.execute(ctx, title=" ", content="正文"))
    assert no_title.success is False


def test_resolve_document_rejects_traversal(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    assert resolve_document("../secret") is None
    assert resolve_document("../../etc/passwd") is None
    meta = save_document(title="t", content="hello", fmt="txt")
    found = resolve_document(meta["id"])
    assert found is not None and found[1].endswith(".txt")


def test_download_route_returns_file_and_404(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    meta = save_document(title="巡检报告", content="# hi", fmt="md")
    response = asyncio.run(download_document(meta["id"]))
    assert str(response.path).replace("\\", "/").lower() == meta["path"].replace("\\", "/").lower()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(download_document("0123456789ab"))
    assert exc.value.status_code == 404
