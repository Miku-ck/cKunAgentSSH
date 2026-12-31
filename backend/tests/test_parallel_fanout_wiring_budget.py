"""T1/T2：多主机映射生产接线、扇出范围过滤与成本护栏（token 上限）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.harness.contracts import LLMOutput, ReinDecision, ToolCall, ToolResult
from agent.harness.strategy_engine import build_fanout_plan
from agent.host_sessions import collect_host_session_map
from agent.tools import ToolContext
from agent.workers import tool as worker_tool
from agent.workers.governed_loop import run_governed_loop
from agent.workers.tool import (
    FANOUT_TOKEN_CAP_MAX, FANOUT_TOKEN_CAP_PER_TASK, FanoutReconTool,
)


# ── T1：host_session_map 生产采集 ─────────────────────────────────────────────


class _FakeBridge:
    def __init__(self, sessions, *, available=True, boom=False):
        self.sessions = sessions
        self.available = available
        self.boom = boom
        self.calls = 0

    def is_available(self):
        return self.available

    async def list_sessions(self, timeout=1.5):
        self.calls += 1
        if self.boom:
            raise RuntimeError("bridge down")
        return self.sessions


@pytest.mark.asyncio
async def test_collect_host_session_map_dedupes_host_and_skips_bad_rows():
    bridge = _FakeBridge([
        {"sessionId": "ssh-1", "host": "10.0.0.1", "name": "web-01"},
        {"sessionId": "ssh-1b", "host": "10.0.0.1", "name": "web-01-dup"},
        {"sessionId": "ssh-2", "host": "10.0.0.2", "name": "db-01"},
        {"sessionId": "", "host": "10.0.0.3"},
        {"sessionId": "ssh-4", "host": "", "name": "no-host"},
    ])
    mp = await collect_host_session_map(
        "对比 10.0.0.1 与 10.0.0.2 的负载", "ssh-1", bridge=bridge)
    assert mp == {"10.0.0.1": "ssh-1", "10.0.0.2": "ssh-2"}
    assert bridge.calls == 1


@pytest.mark.asyncio
async def test_collect_host_session_map_gates_and_degrades_silently():
    # 未开启意图引导 / 单主机任务都不打桥接，避免给普通对话加一次桥往返
    guarded = _FakeBridge([], boom=True)
    assert await collect_host_session_map("对比 10.0.0.1 10.0.0.2", "", enable_intention_guide=False,
                                          bridge=guarded) == {}
    assert await collect_host_session_map("看一下磁盘使用", "ssh-1", bridge=guarded) == {}
    assert guarded.calls == 0

    # 桥接不可用 / 异常一律降级为空 map，绝不阻断 run
    down = _FakeBridge([], available=False)
    assert await collect_host_session_map("对比 10.0.0.1 与 10.0.0.2", bridge=down) == {}
    boom = _FakeBridge([], boom=True)
    assert await collect_host_session_map("对比 10.0.0.1 与 10.0.0.2", bridge=boom) == {}


def _fanout_ctx(task: str, host_session_map: dict[str, str], cur_sid: str = "", cur_host: str = ""):
    meta = {"host_session_map": host_session_map}
    if cur_host:
        meta["target_host"] = cur_host
    return SimpleNamespace(task=task, ssh_session_id=cur_sid, metadata=meta)


def test_build_fanout_plan_only_dispatches_hosts_mentioned_in_task():
    # 生产接线后 map 含用户所有在线终端会话；任务只点名两台时不得顺手巡检第三台
    ctx = _fanout_ctx(
        "对比 10.0.0.1 与 10.0.0.2 的负载与磁盘",
        {"10.0.0.1": "sess-a", "10.0.0.2": "sess-b", "10.0.0.9": "sess-unused"},
        cur_sid="sess-a", cur_host="10.0.0.1",
    )
    tasks, unbound = build_fanout_plan(ctx)
    assert [(t["target_host"], t["ssh_session_id"]) for t in tasks] == [
        ("10.0.0.1", "sess-a"), ("10.0.0.2", "sess-b"),
    ]
    assert unbound == []


def test_build_fanout_plan_matches_hostname_tasks_and_reports_unbound():
    ctx = _fanout_ctx(
        "对比 web-01 与 db-01 的磁盘使用",
        {"web-01": "sess-w", "db-01": "sess-d"},
    )
    tasks, unbound = build_fanout_plan(ctx)
    assert [(t["target_host"], t["ssh_session_id"]) for t in tasks] == [
        ("db-01", "sess-d"), ("web-01", "sess-w"),
    ]
    assert unbound == []

    # 点名三台但只绑定一台 + 另一个未被提及的在线会话：不按机扇出、不碰未被提及主机
    ctx2 = _fanout_ctx(
        "巡检 10.0.0.1 10.0.0.2 10.0.0.3 三台机器",
        {"10.0.0.1": "sess-only", "10.0.0.8": "sess-unused"},
        cur_sid="sess-only", cur_host="10.0.0.1",
    )
    tasks2, unbound2 = build_fanout_plan(ctx2)
    assert unbound2 == ["10.0.0.2", "10.0.0.3"]
    assert len(tasks2) == 4
    assert all(t.get("target_host") == "10.0.0.1" for t in tasks2)


# ── T2：扇出共享 token 预算 ──────────────────────────────────────────────────


class _FakeArtifact:
    def __init__(self, task_id: str, goal: str, target_host: str = ""):
        self.task_id, self.goal, self.target_host = task_id, goal, target_host
        self.status = "completed"

    def render_block(self, index: int) -> str:
        return f"### 子任务 {index}（completed）"


@pytest.mark.asyncio
async def test_fanout_recon_sets_capped_token_budget(monkeypatch):
    captured: list[dict] = []

    class _FakePool:
        def __init__(self, max_concurrency: int = 3, token_cap: int = 0):
            captured.append({"concurrency": max_concurrency, "token_cap": token_cap})

        async def run_batch(self, specs, **_kwargs):
            return [_FakeArtifact(s.task_id, s.goal, s.target_host) for s in specs]

    monkeypatch.setattr(worker_tool, "WorkerPool", _FakePool)
    monkeypatch.setattr(worker_tool, "resolve_subagent_model_config",
                        lambda: {"id": "m", "model_id": "m", "base_url": "http://x", "api_key": "k"})
    gov = SimpleNamespace(reins=object(), saddle=object())
    tctx = ToolContext(conversation_id="c1", ssh_session_id="ssh1", governance=gov)

    tool = FanoutReconTool()
    for n in (2, 8):
        tasks = [{"goal": f"检查项 {i}", "ssh_session_id": f"s{i}"} for i in range(n)]
        res = await tool.execute(tctx, tasks)
        assert res.success is True

    assert captured[0]["token_cap"] == 2 * FANOUT_TOKEN_CAP_PER_TASK
    assert captured[1]["token_cap"] == min(8 * FANOUT_TOKEN_CAP_PER_TASK, FANOUT_TOKEN_CAP_MAX)
    assert "ssh_session_id" in tool.parameters["properties"]["tasks"]["items"]["properties"]


class _LoopLLM:
    """每次都请求一个只读工具并带 token 计数；用于验证触顶后不再追加总结调用。"""

    def __init__(self):
        self.calls = 0

    async def call(self, messages, tools=None, **_kw):
        self.calls += 1
        return LLMOutput(
            content="", prompt_tokens=30, completion_tokens=10,
            tool_calls=[ToolCall(id=f"t{self.calls}", name="sys_overview", args={})],
        )


class _PassReins:
    async def check(self, point, ctx):
        return ReinDecision()


class _RecordingSaddle:
    def __init__(self):
        self.executed = 0

    def schemas(self):
        return [{"type": "function", "function": {"name": "sys_overview"}}]

    async def execute(self, tc, sub_ctx, auto_rollback=False):
        self.executed += 1
        return ToolResult(True, "负载正常"), None


@pytest.mark.asyncio
async def test_governed_loop_budget_guard_stops_without_extra_summary_call():
    llm = _LoopLLM()
    saddle = _RecordingSaddle()
    art = await run_governed_loop(
        goal="检查负载", system_prompt="只读侦察", allowed_tools=("sys_overview",),
        tool_ctx=ToolContext(conversation_id="c1", ssh_session_id="ssh1"),
        reins=_PassReins(), saddle=saddle, llm=llm, max_iterations=4,
        model_cfg={"id": "m", "model_id": "test-model", "base_url": "http://x", "api_key": "k"},
        target_host="h1", budget_guard=lambda p, c: False,
    )
    assert llm.calls == 1, "预算返回 False 后不得再为总结额外调用一次 LLM"
    assert saddle.executed == 0, "触顶的这次响应不应继续执行工具"
    assert art.status == "completed"
    assert "token 预算已耗尽" in art.summary
    assert any("共享 token 预算已耗尽" in item for item in art.unverified_items)


@pytest.mark.asyncio
async def test_worker_pool_shared_budget_cancels_pending_tasks():
    from agent.workers.contracts import WorkerTask
    from agent.workers.pool import WorkerPool

    calls = 0

    async def fake_loop(**kwargs):
        nonlocal calls
        calls += 1
        guard = kwargs.get("budget_guard")
        if guard is not None:
            guard(80, 40)  # 首任务即耗尽共享账本
        return SimpleNamespace(status="completed", summary="ok", goal=kwargs["goal"],
                               target_host="", error="")

    import agent.workers.pool as pool_mod
    orig = pool_mod.run_governed_loop
    pool_mod.run_governed_loop = fake_loop
    try:
        pool = WorkerPool(max_concurrency=1, token_cap=100)
        tasks = [WorkerTask(goal=f"g{i}", task_id=f"t{i}") for i in range(2)]
        arts = await pool.run_batch(tasks, tool_ctx=None, reins=None, saddle=None, llm_factory=object())
    finally:
        pool_mod.run_governed_loop = orig
    assert calls == 1, "账本耗尽后排队中的子任务应被取消，不再启动"
    assert arts[1].status == "canceled" and "预算" in arts[1].error
