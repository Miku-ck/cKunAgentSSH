"""多轮文档操作（P1）回归测试：意图/路由/工具门控 + document_update 版本链 + 索引 + 列表/删除。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

import db as dbpkg
import db._conn as _conn_mod
from agent.document_store import public_artifact, resolve_document, save_document
from agent.harness.driver import Driver
from agent.intent_router import ExecutionStrategy, route_task
from agent.intention import classify, compose_intention_result
from agent.intention_lexicon import IntentionLevel, TaskType
from agent.tools import ToolContext
from agent.tools.builtin.document_tools import (
    DocumentGenerateTool,
    DocumentReadTool,
    DocumentUpdateTool,
)
from db import document_index
from routes.documents import delete_document, download_document, list_documents, preview_document


@pytest.fixture
def doc_db(tmp_workspace):
    """独立 SQLite 库（documents 表自动建），退出恢复原库。"""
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


@pytest.mark.parametrize(
    ("task", "op", "dtype"),
    [
        ("把刚才的文档改成 Word", "update", "docx"),
        ("把刚才那份报告转成 PDF", "update", "pdf"),
        ("把刚才那份 Word 转成 PDF", "update", "pdf"),
        ("在刚才那份报告里加一节预算明细", "update", None),
        ("把刚才文档重写一下", "update", None),
        ("读一下刚才的文档", "read", None),
        ("刚才那份报告写了什么", "read", None),
        ("文档 542e3a6942a8 改成 pptx", "update", "pptx"),
    ],
)
def test_document_operation_detection(task, op, dtype):
    r = classify(task)
    assert r.document_intent is False, task
    assert r.document_op == op, task
    assert r.document_type == dtype, task
    assert r.to_dict()["document_op"] == op


def test_document_operation_negative_cases():
    for task in ("总结一下日志里的错误", "查看一下 /var/log/messages", "写一个 Python 函数计算阶乘"):
        r = classify(task)
        assert r.document_op == "", task
        assert r.document_intent is False, task


def test_generate_still_wins_for_new_document_requests():
    r = classify("刚才那份报告不错，再帮我写一份新的")
    assert r.document_intent is True
    assert r.document_op == "generate"


def test_document_operation_guide_and_route():
    upd = classify("把刚才的文档改成 Word")
    assert "document_update" in upd.guide_prompt
    decision = route_task(upd, "把刚才的文档改成 Word")
    assert decision.strategy == ExecutionStrategy.REACT_DIRECT
    assert decision.reason_codes == ["document_operation_direct"]

    rd = classify("读一下刚才的文档")
    assert "document_read" in rd.guide_prompt
    rd_decision = route_task(rd, "读一下刚才的文档")
    assert rd_decision.strategy == ExecutionStrategy.REACT_DIRECT
    assert rd_decision.reason_codes == ["document_operation_direct"]

    plain = compose_intention_result(
        level=IntentionLevel.TRIVIAL, task_type=TaskType.QUERY,
        is_change=False, confidence=0.8,
    )
    assert plain.document_op == ""


def _schema_names(schema: list[dict]) -> set[str]:
    return {(s.get("function") or {}).get("name", "") for s in schema}


def test_driver_gates_document_tools_by_operation():
    schema = [
        {"type": "function", "function": {"name": "shell_exec"}},
        {"type": "function", "function": {"name": "document_generate"}},
        {"type": "function", "function": {"name": "document_update"}},
    ]
    upd = compose_intention_result(
        level=IntentionLevel.SIMPLE, task_type=TaskType.MODIFY,
        is_change=True, confidence=0.8, document_op="update",
    )
    names = _schema_names(Driver._filter_tools_by_intention(None, schema, upd))
    assert "document_update" in names and "document_generate" not in names
    assert "shell_exec" in names

    gen = compose_intention_result(
        level=IntentionLevel.SIMPLE, task_type=TaskType.QUERY,
        is_change=False, confidence=0.8, document_intent=True, document_type="md",
    )
    names = _schema_names(Driver._filter_tools_by_intention(None, schema, gen))
    assert "document_generate" in names and "document_update" not in names

    plain = compose_intention_result(
        level=IntentionLevel.TRIVIAL, task_type=TaskType.QUERY,
        is_change=False, confidence=0.8,
    )
    names = _schema_names(Driver._filter_tools_by_intention(None, schema, plain))
    assert "document_generate" not in names and "document_update" not in names


def test_public_artifact_strips_internal_fields(doc_env):
    meta = save_document(title="报告", content="正文", fmt="md")
    pub = public_artifact(meta)
    assert "path" not in pub and "sha256" not in pub
    assert pub["version"] == 1 and pub["parent_id"] == ""
    assert isinstance(pub["created_at"], int)
    assert pub["download_url"] == f"/api/documents/{meta['id']}/download"


def test_document_generate_records_index_and_public_artifact(doc_env):
    ctx = ToolContext(conversation_id="conv-1", agent_run_id="run-1")
    res = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="巡检报告", content="# 巡检\n正常", format="md",
    ))
    assert res.success is True and res.artifact is not None
    assert "path" not in res.artifact and "sha256" not in res.artifact
    row = document_index.get_document(res.artifact["id"])
    assert row is not None and row["conversation_id"] == "conv-1"
    assert row["sha256"] and row["version"] == 1


def test_document_update_creates_version_chain(doc_env):
    ctx = ToolContext(conversation_id="conv-2")
    gen = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="方案", content="# 方案\n第一版内容", format="md",
    ))
    old_id = gen.artifact["id"]

    # 仅转格式：content 省略，沿用原文
    upd = asyncio.run(DocumentUpdateTool().execute(
        ctx, document_id=old_id, format="docx",
    ))
    assert upd.success is True, upd.error
    new_art = upd.artifact
    assert new_art["id"] != old_id
    assert new_art["format"] == "docx"
    assert new_art["version"] == 2 and new_art["parent_id"] == old_id
    assert "path" not in new_art
    assert "第 2 版" in upd.output
    # 旧版本仍可访问
    assert resolve_document(old_id) is not None
    assert resolve_document(new_art["id"]) is not None

    # 改内容：新版本正文包含新增章节，旧版不变
    upd2 = asyncio.run(DocumentUpdateTool().execute(
        ctx, document_id=new_art["id"],
        content="# 方案\n第一版内容\n\n## 预算\n新增一节",
    ))
    assert upd2.success is True, upd2.error
    assert upd2.artifact["version"] == 3 and upd2.artifact["format"] == "docx"
    old_path, _ = resolve_document(old_id)
    assert "第一版内容" in old_path.read_text(encoding="utf-8")
    assert "新增一节" not in old_path.read_text(encoding="utf-8")


def test_preview_returns_structured_blocks_and_version_history(doc_env):
    ctx = ToolContext(conversation_id="conv-preview-chain")
    gen = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="方案", content="# 概览\n- 要点一\n\n正文", format="md",
    ))
    upd = asyncio.run(DocumentUpdateTool().execute(
        ctx, document_id=gen.artifact["id"], content="# 概览\n- 要点二\n\n新版正文",
    ))
    assert upd.success is True, upd.error
    prev = asyncio.run(preview_document(upd.artifact["id"]))
    assert [item["version"] for item in prev["versions"]] == [1, 2]
    assert prev["versions"][0]["id"] == gen.artifact["id"]
    assert prev["versions"][1]["id"] == upd.artifact["id"]
    assert prev["structured"]["outline"] == ["概览"]
    types = {block["type"] for block in prev["structured"]["blocks"]}
    assert "heading" in types and "bullet" in types and "paragraph" in types


def test_document_update_defaults_to_latest_in_conversation(doc_env):
    ctx = ToolContext(conversation_id="conv-3")
    gen = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="周报", content="- 完成 A", format="md",
    ))
    upd = asyncio.run(DocumentUpdateTool().execute(ctx, title="周报（修订）"))
    assert upd.success is True, upd.error
    assert upd.artifact["parent_id"] == gen.artifact["id"]
    assert upd.artifact["version"] == 2
    assert upd.artifact["title"] == "周报（修订）"

    other = asyncio.run(DocumentUpdateTool().execute(ToolContext(), document_id=""))
    assert other.success is False
    bad = asyncio.run(DocumentUpdateTool().execute(ctx, document_id="0123456789ab"))
    assert bad.success is False and "不存在" in bad.error
    bad_fmt = asyncio.run(DocumentUpdateTool().execute(ctx, document_id=gen.artifact["id"], format="exe"))
    assert bad_fmt.success is False and "Markdown" in bad_fmt.error


def test_document_read_falls_back_to_latest_in_conversation(doc_env):
    ctx = ToolContext(conversation_id="conv-4")
    gen = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="纪要", content="# 会议纪要\n确认三件事", format="md",
    ))
    res = asyncio.run(DocumentReadTool().execute(ctx))
    assert res.success is True, res.error
    assert "确认三件事" in res.output
    by_id = asyncio.run(DocumentReadTool().execute(ctx, document_id=gen.artifact["id"]))
    assert by_id.success is True and "确认三件事" in by_id.output


def test_document_index_list_and_soft_delete(doc_env):
    m1 = save_document(title="一", content="a", fmt="md")
    document_index.record_document(m1, conversation_id="c1")
    m2 = save_document(title="二", content="b", fmt="md", version=2, parent_id=m1["id"])
    document_index.record_document(m2, conversation_id="c2")
    assert document_index.get_latest_for_conversation("c1")["id"] == m1["id"]
    assert {r["id"] for r in document_index.list_documents()} == {m1["id"], m2["id"]}
    assert [r["id"] for r in document_index.list_documents("c2")] == [m2["id"]]
    assert document_index.mark_deleted(m1["id"]) is True
    assert document_index.mark_deleted(m1["id"]) is False
    assert document_index.get_latest_for_conversation("c1") is None
    assert {r["id"] for r in document_index.list_documents()} == {m2["id"]}
    assert document_index.get_document(m1["id"])["deleted_at"] > 0


def test_document_routes_list_and_delete(doc_env):
    ctx = ToolContext(conversation_id="conv-5")
    gen = asyncio.run(DocumentGenerateTool().execute(
        ctx, title="清单", content="# 清单", format="md",
    ))
    doc_id = gen.artifact["id"]

    listed = asyncio.run(list_documents(conversation_id="conv-5"))
    assert len(listed["items"]) == 1
    item = listed["items"][0]
    assert item["id"] == doc_id and "path" not in item and "sha256" not in item
    assert item["download_url"] == f"/api/documents/{doc_id}/download"

    deleted = asyncio.run(delete_document(doc_id))
    assert deleted == {"id": doc_id, "deleted": True}
    assert resolve_document(doc_id) is None
    with pytest.raises(HTTPException) as exc:
        asyncio.run(download_document(doc_id))
    assert exc.value.status_code == 404
    assert asyncio.run(list_documents(conversation_id="conv-5"))["items"] == []
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(delete_document(doc_id))
    assert exc2.value.status_code == 404
    # 已删除文档不可再作为更新基线
    upd = asyncio.run(DocumentUpdateTool().execute(ctx, document_id=doc_id))
    assert upd.success is False
