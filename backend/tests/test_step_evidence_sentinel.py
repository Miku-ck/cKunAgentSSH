"""步骤完成证据真实性校验（M1-2）— 非零退出码哨兵拦截 + 非哨兵工具不误杀 + 直连兼容。"""
from __future__ import annotations

from pathlib import Path

import pytest

from agent.plan_evidence import (
    _MAX_OBSERVATIONS,
    record_tool_observation,
    validate_step_evidence,
)
from agent.remote_protocol import EXIT_CODE_PREFIX


def _remote_out(rc: int, body: str = "ok") -> str:
    return f"{body}\n[stderr]\n\n{EXIT_CODE_PREFIX}{rc}]"


def _obs(out: str, success: bool = True, tool: str = "shell_exec") -> dict:
    return {"tool": tool, "success": success, "output": out}


def test_direct_context_without_observations_is_untouched():
    ok, reason = validate_step_evidence("completed", "人工说明完成", None)
    assert ok and reason == ""


def test_non_completed_status_skips_observation_gate():
    assert validate_step_evidence("blocked", "", [])[0] is True
    assert validate_step_evidence("in_progress", "", [])[0] is True


def test_completed_without_any_tool_observation_is_rejected():
    ok, reason = validate_step_evidence("completed", "做完了", [])
    assert not ok and "验证" in reason


def test_completed_rejected_when_recent_remote_runs_all_nonzero():
    obs = [_obs(_remote_out(1, "boom1")), _obs(_remote_out(2, "boom2"))]
    ok, reason = validate_step_evidence("completed", "回显里看到了输出", obs)
    assert not ok and "退出码" in reason


def test_completed_allowed_after_latest_run_recovered_zero():
    obs = [_obs(_remote_out(1, "earlier fail")), _obs(_remote_out(0, "now ok"))]
    assert validate_step_evidence("completed", "复测 rc=0", obs)[0] is True


def test_completed_allowed_for_non_sentinel_tools_and_rejected_for_all_failed_tools():
    # 文件读取/知识库等无哨兵工具：有成功返回即放行
    ok, _ = validate_step_evidence("completed", "已核对配置内容", [_obs("port=8080", tool="file_read")])
    assert ok is True
    # 工具级全部失败返回：即使 error 里没有哨兵也不放行
    ok2, _ = validate_step_evidence("completed", "做了", [_obs("boom", success=False)])
    assert ok2 is False


def test_record_tool_observation_skips_bookkeeping_and_pending_delivery_and_bounds():
    buf: list[dict] = []
    record_tool_observation(buf, "step_transition", True, "步骤已更新")
    record_tool_observation(buf, "todo_write", True, "ok")
    record_tool_observation(buf, "shell_exec", True, "not run yet", pending_delivery=True)
    assert buf == []

    for i in range(_MAX_OBSERVATIONS + 5):
        record_tool_observation(buf, "file_read", True, f"line {i}")
    assert len(buf) == _MAX_OBSERVATIONS
    assert buf[-1]["output"] == f"line {_MAX_OBSERVATIONS + 4}"


@pytest.fixture
def step_db(tmp_path):
    import db as dbpkg
    import db._conn as _conn_mod
    from db import goal_plan_store as gp

    original = _conn_mod._db_path
    path = Path(tmp_path) / "step-evidence.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    gp._reset_memo_for_tests()
    try:
        yield gp
    finally:
        dbpkg._close_all_connections()
        if original:
            dbpkg.init_db(original)
        dbpkg._close_all_connections()
        gp._reset_memo_for_tests()


@pytest.mark.asyncio
async def test_step_transition_tool_enforces_observations_end_to_end(step_db):
    import database as db
    from agent.tools import ToolContext
    from agent.tools.builtin.goal_plan_tools import StepTransitionTool
    from db import goal_plan_store as gp

    cid = db.create_conversation("证据测试")["id"]
    goal = gp.create_goal(cid, "g", "验证服务可用")
    gp.revise_goal(goal["goal_id"], 1, {"status": "active"})
    plan = gp.create_plan_with_steps(cid, goal["goal_id"], [{"title": "检查端口"}])
    gp.approve_plan(plan["plan_id"])
    step_id = gp.get_steps(plan["plan_id"])[0]["step_id"]
    gp.update_step_status(step_id, "in_progress")

    shared_obs: list[dict] = [_obs(_remote_out(1), success=True)]
    ctx = ToolContext(conversation_id=cid, agent_run_id="r-test", run_observations=shared_obs)
    tool = StepTransitionTool()

    bad = await tool.execute(ctx, step_id=step_id, to_status="completed", evidence="监听检查输出")
    assert bad.success is False
    assert gp.get_steps(plan["plan_id"])[0]["status"] == "in_progress"

    # 同列表原地追加一次成功验证 → 放行并落库
    record_tool_observation(shared_obs, "shell_exec", True, _remote_out(0))
    good = await tool.execute(ctx, step_id=step_id, to_status="completed", evidence="复测 exit 0")
    assert good.success is True
    assert gp.get_steps(plan["plan_id"])[0]["status"] == "completed"


@pytest.mark.asyncio
async def test_step_transition_tool_direct_context_keeps_legacy_behavior(step_db):
    import database as db
    from agent.tools import ToolContext
    from agent.tools.builtin.goal_plan_tools import StepTransitionTool
    from db import goal_plan_store as gp

    cid = db.create_conversation("直连兼容")["id"]
    goal = gp.create_goal(cid, "g", "目标")
    gp.revise_goal(goal["goal_id"], 1, {"status": "active"})
    plan = gp.create_plan_with_steps(cid, goal["goal_id"], [{"title": "s1"}])
    gp.approve_plan(plan["plan_id"])
    step_id = gp.get_steps(plan["plan_id"])[0]["step_id"]
    gp.update_step_status(step_id, "in_progress")

    # run_observations 默认 None：直连老调用方不被新增校验阻断
    res = await StepTransitionTool().execute(
        ToolContext(conversation_id=cid), step_id=step_id, to_status="completed", evidence="done")
    assert res.success is True


@pytest.mark.asyncio
async def test_saddle_records_observations_into_run_context_for_tool():
    """接线守卫：Saddle 真实执行结果写进 ctx.metadata 共享列表，新构造的 ToolContext 读得到。"""
    from agent.harness.contracts import AgentConfig, RunContext, ToolCall
    from agent.harness.saddle import Saddle
    from agent.tools import BaseTool, ToolMeta, ToolRegistry, ToolResult

    class FakeRemoteTool(BaseTool):
        name = "fake_probe"
        meta = ToolMeta(risk_level="safe", reversible=True, idempotent=False)

        async def execute(self, context, **kwargs):
            return ToolResult(True, _remote_out(7, "probe failed"))

    registry = ToolRegistry()
    registry.register(FakeRemoteTool())
    saddle = Saddle(registry=registry)
    ctx = RunContext.new("probe", config=AgentConfig(max_wall_clock_s=0))

    result, _ = await saddle.execute(ToolCall(id="c1", name="fake_probe", args={}), ctx)
    assert result.success is True  # 工具本身返回 success=True，但哨兵 rc=7

    fresh_tool_ctx = saddle._build_tool_context(ctx)
    assert fresh_tool_ctx.run_observations is ctx.metadata["_recent_tool_observations"]
    ok, _ = validate_step_evidence("completed", "看到输出", fresh_tool_ctx.run_observations)
    assert ok is False  # rc=7 非零，即便 evidence 非空也拒绝
