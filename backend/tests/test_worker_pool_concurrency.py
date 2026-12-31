"""WorkerPool 并发/互斥/超时/预算/异常隔离与受限循环内核测试。"""
import asyncio
import time

import pytest

from agent.harness.contracts import LLMOutput, ReinDecision, ToolCall, ToolResult
from agent.tools import ToolContext
from agent.workers.contracts import WorkerTask
from agent.workers.governed_loop import run_governed_loop
from agent.workers.pool import WorkerPool


class FakeReins:
    def __init__(self):
        self.seen = []

    async def check(self, point, ctx):
        tc = getattr(ctx, "current_tool_call", None) or {}
        self.seen.append((point, tc.get("tool")))
        return ReinDecision()


class FakeSaddle:
    def __init__(self, tool_sleep: float = 0.0):
        self.tool_sleep = tool_sleep
        self.executed = []  # (tool_name, host, start, end)

    def schemas(self):
        names = ("sys_overview", "log_read", "file_read", "shell_exec")
        return [{"type": "function", "function": {"name": n}} for n in names]

    async def execute(self, tc, sub_ctx, auto_rollback=False):
        start = time.monotonic()
        if self.tool_sleep:
            await asyncio.sleep(self.tool_sleep)
        end = time.monotonic()
        host = str(sub_ctx.metadata.get("target_host") or "")
        self.executed.append((tc.name, host, start, end))
        return ToolResult(True, "ok"), None


class GoalLLM:
    """按 user 消息里的 goal 文本决定行为的可注入 LLM（并发下无共享游标竞态）。"""

    def __init__(self, on_call, pt: int = 10, ct: int = 5):
        self.on_call = on_call
        self.pt = pt
        self.ct = ct
        self.calls = 0

    async def call(self, messages, **_kw):
        self.calls += 1
        goal_line = messages[1]["content"].splitlines()[0]
        turn = sum(1 for m in messages if m.get("role") == "tool")
        out = self.on_call(goal_line, turn)
        if isinstance(out, float):
            await asyncio.sleep(out)
            return LLMOutput(content=f"结论:{goal_line}", prompt_tokens=self.pt, completion_tokens=self.ct)
        return LLMOutput(content=out[0] if out else "", tool_calls=out[1] if len(out) > 1 else [],
                         prompt_tokens=self.pt, completion_tokens=self.ct)


def _ctx():
    return ToolContext(ssh_session_id="s1", conversation_id="c1", environment="test")


def _overlap(a, b):
    return a[2] < b[3] and b[2] < a[3]


@pytest.mark.asyncio
async def test_read_fanout_respects_semaphore_and_runs_in_parallel():
    active = {"now": 0, "peak": 0}

    async def slow_call(messages, **kw):
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        try:
            await asyncio.sleep(0.1)
            return LLMOutput(content=f"ok:{messages[1]['content'][:20]}",
                             prompt_tokens=1, completion_tokens=1)
        finally:
            active["now"] -= 1

    from types import SimpleNamespace
    tasks = [WorkerTask(goal=f"task-{i}") for i in range(6)]
    pool = WorkerPool(max_concurrency=3)
    t0 = time.monotonic()
    arts = await pool.run_batch(tasks, tool_ctx=_ctx(), reins=FakeReins(),
                                saddle=FakeSaddle(), model_cfg={"model_id": "m"},
                                llm_factory=lambda: SimpleNamespace(call=slow_call))
    elapsed = time.monotonic() - t0
    assert all(a.status == "completed" for a in arts)
    assert [a.goal for a in arts] == [t.goal for t in tasks], "结果顺序与输入一致"
    assert active["peak"] == 3, f"并发峰值应等于槽位数 3，实际 {active['peak']}"
    assert elapsed < 0.55, f"6 个任务 3 路并发应远小于串行耗时，实际 {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_governed_loop_enforces_total_wall_clock_timeout():
    class HangingLLM:
        async def call(self, **_kw):
            await asyncio.sleep(30.0)
            return LLMOutput(content="never")

    t0 = time.monotonic()
    art = await run_governed_loop(
        goal="hang", system_prompt="sys", tool_ctx=_ctx(),
        reins=FakeReins(), saddle=FakeSaddle(), llm=HangingLLM(),
        model_cfg={"model_id": "m"}, timeout_s=0.6,
    )
    elapsed = time.monotonic() - t0
    assert art.status == "timeout"
    assert "整体超时" in art.error and art.unverified_items
    assert elapsed < 3.0, f"总墙钟超时必须强制生效，实际耗时 {elapsed:.2f}s"


@pytest.mark.asyncio
async def test_write_host_lock_serializes_same_host_but_not_other_hosts():
    llm = GoalLLM(lambda goal, turn: ("", [ToolCall(id="t1", name="shell_exec", args={})]) if turn == 0
                  else ("写完成", []))
    saddle = FakeSaddle(tool_sleep=0.15)
    tasks = [
        WorkerTask(goal="w1", kind="write", target_host="h1", allowed_tools=("shell_exec",)),
        WorkerTask(goal="w2", kind="write", target_host="h1", allowed_tools=("shell_exec",)),
        WorkerTask(goal="w3", kind="write", target_host="h2", allowed_tools=("shell_exec",)),
    ]
    pool = WorkerPool(max_concurrency=3)
    arts = await pool.run_batch(tasks, tool_ctx=_ctx(), reins=FakeReins(), saddle=saddle,
                                model_cfg={"model_id": "m"}, llm_factory=lambda: llm)
    assert all(a.status == "completed" for a in arts)
    h1 = sorted([e for e in saddle.executed if e[1] == "h1"], key=lambda e: e[2])
    h2 = [e for e in saddle.executed if e[1] == "h2"]
    assert len(h1) == 2 and len(h2) == 1
    assert not _overlap(h1[0], h1[1]), "同一目标主机的两个写任务绝不能并发执行"
    assert _overlap(h1[0], h2[0]) or _overlap(h1[1], h2[0]), "不同主机写任务应可并行"


@pytest.mark.asyncio
async def test_queued_write_on_host_lock_does_not_starve_other_semaphore_slots():
    def tool_for(goal: str):
        name = "shell_exec" if goal.startswith("w") else "sys_overview"
        return ToolCall(id="t1", name=name, args={})

    llm = GoalLLM(lambda goal, turn: ("", [tool_for(goal)]) if turn == 0 else ("done", []))
    saddle = FakeSaddle(tool_sleep=0.2)
    tasks = [
        WorkerTask(goal="w1", kind="write", target_host="h1", allowed_tools=("shell_exec",)),
        WorkerTask(goal="w2", kind="write", target_host="h1", allowed_tools=("shell_exec",)),
        WorkerTask(goal="r1", kind="recon", target_host="h2"),  # 只读任务不占主机写锁
    ]
    pool = WorkerPool(max_concurrency=2)
    await pool.run_batch(tasks, tool_ctx=_ctx(), reins=FakeReins(), saddle=saddle,
                         model_cfg={"model_id": "m"}, llm_factory=lambda: llm)
    h1_times = sorted(e[2] for e in saddle.executed if e[1] == "h1")
    r1_start = next(e[2] for e in saddle.executed if e[0] == "sys_overview")
    assert r1_start < h1_times[1], "第二个排队写任务占主机锁外等待，不该挤占并发槽阻塞只读任务"


@pytest.mark.asyncio
async def test_single_worker_failure_isolated_from_batch():
    class MixedLLM:
        async def call(self, messages, **_kw):
            goal_line = messages[1]["content"]
            if "BAD" in goal_line:
                raise RuntimeError("boom-llm")
            return LLMOutput(content="ok-" + goal_line, prompt_tokens=1, completion_tokens=1)

    tasks = [WorkerTask(goal="ok-1"), WorkerTask(goal="BAD-task"), WorkerTask(goal="ok-2")]
    pool = WorkerPool(max_concurrency=3)
    arts = await pool.run_batch(tasks, tool_ctx=_ctx(), reins=FakeReins(), saddle=FakeSaddle(),
                                model_cfg={"model_id": "m"}, llm_factory=lambda: MixedLLM())
    assert [a.status for a in arts] == ["completed", "failed", "completed"]
    assert "boom-llm" in arts[1].error
    assert arts[0].summary.startswith("ok-") and arts[2].summary.startswith("ok-")


@pytest.mark.asyncio
async def test_shared_token_budget_cancels_queued_tasks():
    calls = {"n": 0}

    class TokenLLM:
        async def call(self, **_kw):
            calls["n"] += 1
            return LLMOutput(content="结论", prompt_tokens=60, completion_tokens=10)

    pool = WorkerPool(max_concurrency=1, token_cap=100)
    tasks = [WorkerTask(goal=f"t{i}") for i in range(4)]
    arts = await pool.run_batch(tasks, tool_ctx=_ctx(), reins=FakeReins(), saddle=FakeSaddle(),
                                model_cfg={"model_id": "m"}, llm_factory=lambda: TokenLLM())
    assert calls["n"] == 2, "第 2 次调用后账本 140>100 即耗尽，第 3/4 个任务不应再调 LLM"
    assert arts[2].status == "canceled" and arts[3].status == "canceled"
    assert "预算" in (arts[1].summary + " ".join(arts[1].unverified_items))


@pytest.mark.asyncio
async def test_recon_kind_rejects_write_tools_before_llm():
    class NeverLLM:
        async def call(self, **_kw):
            raise AssertionError("不应发起 LLM 调用")

    art = await run_governed_loop(
        goal="bad whitelist", system_prompt="sys", allowed_tools=("shell_exec",),
        kind="recon", tool_ctx=_ctx(), reins=FakeReins(), saddle=FakeSaddle(),
        llm=NeverLLM(), model_cfg={"model_id": "m"},
    )
    assert art.status == "failed" and "只读白名单" in art.error
