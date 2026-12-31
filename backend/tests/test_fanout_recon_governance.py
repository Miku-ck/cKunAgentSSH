"""fanout_recon 工具治理门：白名单硬约束、治理通道强制、plan_mode 内层继承与参数校验。"""
from types import SimpleNamespace

import pytest

from agent.harness.contracts import LLMOutput, ReinDecision, ReinPoint, ToolCall, ToolResult
from agent.harness.reins.plan_mode import (
    PLAN_READ_ONLY_TOOLS, PlanModeGuard, classify_plan_action,
)
from agent.tools import ToolContext
from agent.workers.tool import FanoutReconTool

_MODEL_CFG = {"id": "m1", "model_id": "test-model", "base_url": "http://llm.test/v1", "api_key": "k"}


@pytest.fixture(autouse=True)
def _fake_model(monkeypatch):
    monkeypatch.setattr("agent.workers.tool.resolve_subagent_model_config", lambda: _MODEL_CFG)


class ScriptedLLM:
    """先尝试调白名单外的 shell_exec，被拒后再给结论。"""
    def __init__(self, script):
        self.script = list(script)
        self.seen_tools = []

    async def call(self, messages, tools=None, **_kw):
        self.seen_tools.append([s.get("function", {}).get("name") for s in (tools or [])])
        if self.script:
            return self.script.pop(0)
        return LLMOutput(content="默认结论")


class RecordingSaddle:
    def __init__(self):
        self.executed = []

    def schemas(self):
        names = ("sys_overview", "file_read", "shell_exec", "file_write")
        return [{"type": "function", "function": {"name": n}} for n in names]

    async def execute(self, tc, sub_ctx, auto_rollback=False):
        self.executed.append((tc.name, sub_ctx))
        return ToolResult(True, "观测正常"), None


class PassReins:
    async def check(self, point, ctx):
        return ReinDecision()


class PlanGuardReins:
    """真实 PlanModeGuard 接入 Worker 循环（验证子上下文继承 permission_mode 后真的被拦）。"""
    def __init__(self):
        self.guard = PlanModeGuard()

    async def check(self, point, ctx):
        if point == ReinPoint.PRE_TOOL_CALL:
            return await self.guard.check(ctx)
        return ReinDecision()


def _tool_ctx(gov, reins, saddle, run_metadata=None):
    gov_obj = gov
    if gov_obj is not None and run_metadata is not None:
        gov_obj.run_metadata = run_metadata
    return ToolContext(conversation_id="c1", ssh_session_id="ssh1", governance=gov_obj)


def _patch_llm(monkeypatch, llm):
    import agent.harness.llm_client as m
    orig = m.StreamLLMClient

    class FakeClient:
        def __init__(self, **kw):
            pass
        async def call(self, messages, tools=None, **kw):
            return await llm.call(messages=messages, tools=tools, **kw)

    m.StreamLLMClient = FakeClient
    return orig, m


@pytest.mark.asyncio
async def test_fanout_requires_governance_and_validates_tasks():
    t = FanoutReconTool()
    r1 = await t.execute(ToolContext(governance=None), [{"goal": "x"}])
    assert r1.success is False and "governance" in r1.error

    reins, saddle = PassReins(), RecordingSaddle()
    gov = SimpleNamespace(reins=reins, saddle=saddle)
    ctx = _tool_ctx(gov, reins, saddle)
    assert (await t.execute(ctx, [])).success is False
    assert (await t.execute(ctx, [{"goal": "t"}] * 9)).success is False
    assert "8" in (await t.execute(ctx, [{"goal": "t"}] * 9)).error
    assert (await t.execute(ctx, [{"goal": "  "}])).success is False
    assert (await t.execute(ctx, ["not-a-dict"])).success is False
    assert saddle.executed == []


@pytest.mark.asyncio
async def test_fanout_whitelist_blocks_shell_exec_even_inside_subagents(monkeypatch):
    llm = ScriptedLLM([
        LLMOutput(tool_calls=[ToolCall(id="a", name="shell_exec", args={"command": "rm -rf /"})]),
        LLMOutput(content="结论A：未执行危险命令"),
        LLMOutput(tool_calls=[ToolCall(id="b", name="sys_overview", args={})]),
        LLMOutput(content="结论B：负载正常"),
    ])
    orig, mod = _patch_llm(monkeypatch, llm)
    reins, saddle = PassReins(), RecordingSaddle()
    ctx = _tool_ctx(SimpleNamespace(reins=reins, saddle=saddle), reins, saddle)
    try:
        res = await FanoutReconTool().execute(ctx, [{"goal": "A"}, {"goal": "B"}])
    finally:
        mod.StreamLLMClient = orig
    assert res.success is True
    assert "子任务 1" in res.output and "子任务 2" in res.output
    assert saddle.executed, "至少应执行合法的 sys_overview 观测"
    assert all(e[0] != "shell_exec" for e in saddle.executed), "子任务里的 shell_exec 绝不能到达 Saddle"
    assert all(e[0] == "sys_overview" for e in saddle.executed)
    # LLM 拿到的 schema 面也不含 shell_exec / file_write
    assert all("shell_exec" not in names and "file_write" not in names for names in llm.seen_tools)


@pytest.mark.asyncio
async def test_fanout_inherits_plan_mode_into_worker_subctx(monkeypatch):
    llm = ScriptedLLM([LLMOutput(tool_calls=[ToolCall(id="c", name="sys_overview", args={})]),
                       LLMOutput(content="ok")])
    orig, mod = _patch_llm(monkeypatch, llm)
    reins, saddle = PlanGuardReins(), RecordingSaddle()
    gov = SimpleNamespace(reins=reins, saddle=saddle)
    ctx = _tool_ctx(gov, reins, saddle, run_metadata={"permission_mode": "plan"})
    try:
        res = await FanoutReconTool().execute(ctx, [{"goal": "查概览"}])
    finally:
        mod.StreamLLMClient = orig
    assert res.success is True
    assert saddle.executed and saddle.executed[0][1].metadata.get("permission_mode") == "plan"
    # 子 Worker 确实继承了计划档权限模式；写工具由 PlanModeGuard 直接拦截在下方测试钉住


def test_fanout_plan_mode_classification_and_whitelist_subset():
    ok, reason = classify_plan_action("fanout_recon", {"tasks": [{"goal": "查磁盘"}]})
    assert ok is True, reason
    ok_sub, _ = classify_plan_action("spawn_subagent", {"task": "x"})
    assert ok_sub is False, "spawn_subagent 在 plan 档仍应被禁（逃逸口语义不变）"

    import asyncio
    from agent.harness.contracts import RunContext, AgentConfig
    ctx = RunContext.new("t", config=AgentConfig())
    ctx.metadata["permission_mode"] = "plan"
    ctx.current_tool_call = {"tool": "file_write", "args": {"path": "/tmp/x", "content": "y"}}
    d = asyncio.run(PlanModeGuard().check(ctx))
    assert d.intercepted is True
    assert "fanout_recon" in PLAN_READ_ONLY_TOOLS
