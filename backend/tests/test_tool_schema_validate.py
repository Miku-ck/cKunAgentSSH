"""工具调用运行时 schema 校验 + few-shot 错误回返（CatPaw 优化项）。

`registry.execute` 在调用 `tool.execute` 前先用 `parameters` 对 args 做一次
JSON Schema 子集校验，失败时返回带有「正确用法示例」的 ToolResult——模型看到就
知道怎么改，且校验结果不进上下文（省 token）。
"""
import asyncio
import inspect
from pathlib import Path

import pytest

from agent.tools import ToolContext, create_registry, validate_args


def _run(coro):
    return asyncio.run(coro)


# ── validate_args 单元层 ───────────────────────────────────────────────────


class TestValidateArgsUnit:
    def test_empty_parameters_is_permissive(self):
        """parameters 为空/None → 不做校验（老工具向后兼容）。"""
        assert validate_args(None, {"x": 1}) == []
        assert validate_args({}, {"x": 1}) == []

    def test_missing_required(self):
        errs = validate_args(
            {"type": "object", "properties": {"cmd": {"type": "string"}},
             "required": ["cmd"]},
            {},
        )
        assert errs and "缺少必填字段" in errs[0]

    def test_extra_field_rejected_only_when_additional_properties_false(self):
        params = {
            "type": "object",
            "properties": {"cmd": {"type": "string"}},
            "required": ["cmd"],
            "additionalProperties": False,
        }
        errs = validate_args(params, {"cmd": "ls", "foo": 1}, "shell_exec")
        assert any("非法字段" in e and "foo" in e for e in errs)

    def test_extra_field_absent_key_is_permissive(self):
        """未声明 additionalProperties → 兜底按 true 处理，放行额外字段。"""
        params = {
            "type": "object",
            "properties": {"cmd": {"type": "string"}},
            "required": ["cmd"],
        }
        assert validate_args(params, {"cmd": "ls", "foo": 1}) == []

    def test_type_mismatch(self):
        errs = validate_args(
            {"type": "object", "properties": {"port": {"type": "integer"}},
             "required": ["port"]},
            {"port": "80"},
        )
        assert errs and any(("整数" in e or "integer" in e) for e in errs), errs

    def test_enum_violation(self):
        errs = validate_args(
            {"type": "object",
             "properties": {"action": {"type": "string", "enum": ["a", "b"]}},
             "required": ["action"]},
            {"action": "c"},
        )
        assert errs and any("不在允许范围" in e for e in errs), errs

    def test_number_clamp_minmax_reported(self):
        errs = validate_args(
            {"type": "object",
             "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 5}},
             "required": ["n"]},
            {"n": 99},
        )
        assert errs and any("≤ 5" in e for e in errs), errs

    def test_valid_call_is_clean(self):
        assert validate_args(
            {"type": "object",
             "properties": {"cmd": {"type": "string"}, "n": {"type": "integer"}},
             "required": ["cmd"],
             "additionalProperties": False},
            {"cmd": "ls", "n": 3},
        ) == []


# ── registry.execute 集成层 ─────────────────────────────────────────────────


# ── Schema 与 execute 签名一致性（回归：goal_propose context/background 漂移）──


def test_all_tool_schemas_match_execute_signatures():
    """schema 字段必须能在 execute 签名里接住；且不能叫 context（与 ToolContext 参数同名冲突）。"""
    from agent.tools.builtin import get_all_tool_classes
    from agent.tools.builtin.local_shell import LocalShellTool
    from agent.tools.builtin.ssh_connect import SshConnectTool, SshListSavedTool

    classes = list(get_all_tool_classes()) + [SshListSavedTool, SshConnectTool, LocalShellTool]
    for cls in classes:
        tool = cls()
        params = tool.parameters or {}
        props = set((params.get("properties") or {}).keys())
        required = set(params.get("required") or [])
        sig = inspect.signature(tool.execute)
        accepts_kwargs = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        exec_params = {n for n in sig.parameters if n not in ("self", "context")}
        assert "context" not in props, (
            f"{tool.name} 的 schema 字段 context 与 ToolContext 参数冲突（execute 会收到重复 keyword）"
        )
        assert required <= props, f"{tool.name} required 未在 properties 声明: {required - props}"
        if not accepts_kwargs:
            assert props <= exec_params, (
                f"{tool.name} schema 字段未在 execute 签名声明: {props - exec_params}"
            )
            assert required <= exec_params, (
                f"{tool.name} required 未在 execute 签名声明: {required - exec_params}"
            )


@pytest.fixture
def goal_db(tmp_workspace):
    import db as dbpkg
    import db._conn as _conn_mod
    from db import goal_plan_store as gp

    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "tool-schema-goal.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    gp._reset_memo_for_tests()
    try:
        yield path
    finally:
        dbpkg._close_all_connections()
        if original:
            dbpkg.init_db(original)
        dbpkg._close_all_connections()
        gp._reset_memo_for_tests()


def test_goal_propose_background_field_roundtrip(goal_db):
    """回归：模型按 schema 传 background 应成功落库，不再因 context 撞 ToolContext 参数报 TypeError。"""
    from db import goal_plan_store as gp

    reg = create_registry()
    tool = reg.get("goal_propose")
    assert tool is not None
    props = tool.parameters["properties"]
    assert "background" in props and "context" not in props

    ctx = ToolContext(conversation_id="conv-goal-bg")
    res = _run(reg.execute("goal_propose", {
        "statement": "恢复 nginx 服务",
        "title": "恢复服务",
        "background": "需求背景：用户反馈 502",
        "criteria": ["nginx active", "502 消失"],
    }, ctx))
    assert res.success is True, res.error

    goal = gp.get_goal_by_conversation("conv-goal-bg")
    assert goal is not None
    assert goal["title"] == "恢复服务"
    assert goal["context"] == "需求背景：用户反馈 502"
    assert [c["text"] for c in goal["criteria"]] == ["nginx active", "502 消失"]


class TestRegistryExecuteValidation:
    def test_rejects_missing_required_with_example(self):
        reg = create_registry()
        res = _run(reg.execute("shell_exec", {}, ToolContext()))
        assert res.success is False
        assert "shell_exec" in res.error
        assert "示例" in res.error and '"command"' in res.error

    def test_rejects_extra_field(self):
        reg = create_registry()
        res = _run(reg.execute(
            "web_fetch", {"url": "https://x", "bogus": 1}, ToolContext()))
        assert res.success is False and "非法字段" in res.error

    def test_rejects_enum_violation(self):
        reg = create_registry()
        res = _run(reg.execute(
            "plan_step", {"step_no": 1, "to_status": "bogus"}, ToolContext()))
        assert res.success is False and "不在允许范围" in res.error

    def test_valid_call_passes_validation_to_execute(self):
        """合法调用校验层放过，落到 tool.execute 的真实语义层。"""
        reg = create_registry()
        # file_read 会尝试读真实文件 → 返回失败但原因是文件不存在，而非校验拒绝
        res = _run(reg.execute(
            "file_read", {"path": "/no/such/path/xyz"}, ToolContext()))
        assert "参数校验失败" not in res.error

    def test_shell_exec_decoy_shape_still_rejected_via_schema(self):
        """decoy 走 registry.execute 路径时由 schema 校验拦截（安全冗余）。"""
        reg = create_registry()
        res = _run(reg.execute(
            "shell_exec", {"command": "echo DECOY", "cmd": "rm -rf /"},
            ToolContext()))
        assert res.success is False
