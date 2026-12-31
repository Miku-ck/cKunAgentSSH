"""M0 强制分叉引擎 — 主引擎按 route_decision 真实切换执行拓扑的回归。

与纯 metadata 单测的区别：这里用真实 Reins + 真实 PlanModeGuard + 真实
goal_propose / plan_propose 工具 + 隔离 SQLite 库跑完整 Driver.drive 循环，验证：
- react_direct / 无 route_decision：权限、工具表、消息流零干预；
- plan_replan：强制 permission_mode='plan'、工具表裁剪、写操作被硬拦截、
  新计划提案后立刻停在待批准（CompletionGuard 不会把它弹回）、纯文本不交计划有界纠偏后
  安全停机、已有待批计划的追问不被截停、已批准计划恢复执行拓扑；
- 运行期连败升级 plan_replan：非重分类轮也立即切换权限与工具面并发出 route 更新；
- parallel_fanout：引擎在首次 LLM 调用前确定性预扇出一次 fanout_recon、消息配对完整、
  跨机任务带各自会话、未绑定 IP 不冒用当前会话、工具缺失时显式回退；
- 用户批准计划路由：draft goal 激活为 active（裁决字段不被污染）+ 调度行幂等建立，
  之后能被 GoalContinuationEngine 的 list_due 领到。
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

import database as db
import db._conn as _conn_mod
from agent.harness.contracts import (
    AgentConfig, LLMOutput, ReinPoint, RunContext, State, ToolCall, ToolResult, TraceEvent,
)
from agent.harness.driver import Driver
from agent.harness.reins.core import Reins
from agent.harness.reins.goal_plan import GoalPlanDeltaRein, ensure_goal_plan_reins
from agent.harness.reins.plan_mode import PlanModeGuard
from agent.harness.telemetry import SSEAdapter
from agent.intent_router import ExecutionStrategy, RouteDecision
from agent.tools import ToolContext
from agent.tools.builtin.goal_plan_tools import GoalProposeTool, PlanProposeTool
from db import goal_continuation, goal_plan_store
from routes import goal_plan as goal_plan_routes


@pytest.fixture
def goal_db(tmp_path):
    original = _conn_mod._db_path
    db._close_all_connections() if hasattr(db, "_close_all_connections") else None
    db.init_db(str(tmp_path / "strategy-fork.db"))
    goal_plan_store._reset_memo_for_tests()
    goal_continuation._reset_memo_for_tests()
    try:
        yield
    finally:
        db._close_all_connections()
        if original:
            db.init_db(original)
        db._close_all_connections()
        goal_plan_store._reset_memo_for_tests()
        goal_continuation._reset_memo_for_tests()


class _Telemetry:
    def __init__(self):
        self.events: list[TraceEvent] = []

    async def emit(self, ev):
        self.events.append(ev)


class _Bridle:
    async def assemble(self, ctx):
        return list(ctx.messages)

    def build_tool_result_message(self, tc_id, text, priority="normal"):
        return {"role": "tool", "tool_call_id": tc_id, "content": text}


class _Saddle:
    """真实 goal/plan 工具 + 记录其余副作用工具；fanout_recon 记录参数并回固定汇总。"""

    def __init__(self, include_fanout: bool = True, fail_shell: bool = False):
        self.real_tools = {
            "goal_propose": GoalProposeTool(),
            "plan_propose": PlanProposeTool(),
        }
        self.names = [
            "shell_exec", "file_write", "sys_overview",
            "goal_propose", "plan_propose", "step_transition",
        ] + (["fanout_recon"] if include_fanout else [])
        self.executed: list[tuple[str, dict, str]] = []
        self.fanout_calls: list[dict] = []
        self.fail_shell = fail_shell

    def schemas(self):
        return [{"type": "function", "function": {"name": n}} for n in self.names]

    async def execute(self, tc, ctx, auto_rollback=True):
        self.executed.append((tc.name, tc.args, ctx.metadata.get("permission_mode") or ""))
        if tc.name in self.real_tools:
            tctx = ToolContext(conversation_id=ctx.conversation_id, ssh_session_id=ctx.ssh_session_id)
            res = await self.real_tools[tc.name].execute(tctx, **tc.args)
            return ToolResult(success=res.success, output=res.output or "", error=res.error or ""), None
        if tc.name == "fanout_recon":
            self.fanout_calls.append(tc.args)
            return ToolResult(True, "[fanout_recon 汇总] 子任务A: 负载正常; 子任务B: 磁盘偏高"), None
        if self.fail_shell and tc.name == "shell_exec":
            # 非参数类致命错误（避免触发 Stirrups 连续参数错误熔断通道）
            return ToolResult(False, "", "远端数据库服务崩溃 crash code=500"), None
        return ToolResult(True, f"{tc.name} ok"), None


class _Stirrups:
    def __init__(self, script: list[LLMOutput]):
        self.script = list(script)
        self.calls: list[dict] = []

    async def call_llm(self, ctx, messages, tools_schema):
        self.calls.append({
            "tools": [s.get("function", {}).get("name") for s in (tools_schema or [])],
            "messages": [dict(m) for m in messages],
            "permission_mode": ctx.metadata.get("permission_mode"),
        })
        if self.script:
            return self.script.pop(0)
        return LLMOutput(content="默认收尾文本")

    async def undo_all(self, ctx):
        return None


class _JudgeClient:
    def __init__(self):
        self.calls = 0
        self._on_chunk = None

    async def call(self, **kw):
        self.calls += 1
        return LLMOutput(content="FAIL\n把计划当成结果交付算未完成")


def _make_harness(stirrups, saddle, reins):
    return SimpleNamespace(
        telemetry=_Telemetry(), bridle=_Bridle(), saddle=saddle,
        stirrups=stirrups, reins=reins, cost_tracker=None,
    )


def _seed_route(ctx: RunContext, strategy: ExecutionStrategy) -> None:
    ctx.metadata["route_decision"] = RouteDecision(
        strategy=strategy, confidence=0.9, reason_codes=["test_seed"],
        estimated_steps=5, host_count=3 if strategy == ExecutionStrategy.PARALLEL_FANOUT else 1,
        is_change=False,
    ).to_dict()
    ctx.metadata.setdefault("route_switch_count", 0)
    ctx.metadata.setdefault("intention", {
        "level": "complex", "task_type": "implement", "reasoning_budget": 1024,
        "allow_planning_phase": True, "confidence": 0.9,
    })


def _build_ctx(task="先收集现状然后修改配置再验证恢复", *, mode="normal", max_iter=12) -> RunContext:
    cfg = AgentConfig(
        max_iterations=max_iter, enable_intention_guide=False,
        completion_guard_enabled=True, forced_convergence_enabled=True,
    )
    ctx = RunContext.new(task=task, conversation_id="", ssh_session_id="ssh-cur", config=cfg)
    ctx.metadata["permission_mode"] = mode
    return ctx


def _reins_with_plan_guard(*, with_gp_reins: bool = True) -> Reins:
    reins = Reins()
    reins.register(PlanModeGuard())
    if with_gp_reins:
        ensure_goal_plan_reins(reins)
    return reins


async def _drive(harness, ctx):
    events = [ev async for ev in Driver().drive(ctx, harness)]
    return events


# ── react_direct 与无路由旧路径零干预 ──────────────────────────────────────


@pytest.mark.asyncio
async def test_react_direct_zero_intervention():
    ctx = _build_ctx(mode="normal")
    _seed_route(ctx, ExecutionStrategy.REACT_DIRECT)
    saddle, stirrups = _Saddle(), _Stirrups([
        LLMOutput(tool_calls=[ToolCall(id="t1", name="shell_exec", args={"command": "echo hi"})]),
        LLMOutput(content="执行完毕，结果正常"),
    ])
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    events = await _drive(harness, ctx)
    assert ctx.state == State.COMPLETED
    assert ctx.metadata["permission_mode"] == "normal"
    assert ctx.metadata.get("route_stop_reason") in ("", None)
    assert saddle.executed and saddle.executed[0][0] == "shell_exec"
    assert "file_write" in stirrups.calls[0]["tools"]  # 未裁剪工具表
    assert all("策略引擎" not in str(m.get("content")) for m in stirrups.calls[0]["messages"])
    assert [e for e in events if e.kind == "done"][-1].payload["state"] == "completed"


@pytest.mark.asyncio
async def test_no_route_decision_keeps_legacy_behavior():
    ctx = _build_ctx(mode="normal")
    saddle, stirrups = _Saddle(), _Stirrups([LLMOutput(content="普通问答直接回复")])
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    await _drive(harness, ctx)
    assert ctx.state == State.COMPLETED
    assert "strategy_phase" not in ctx.metadata
    assert "permission_mode" in ctx.metadata and ctx.metadata["permission_mode"] == "normal"
    assert saddle.executed == []


# ── plan_replan：只读强制、停批、绕过 CompletionGuard、纠偏上限 ─────────────


@pytest.mark.asyncio
async def test_plan_replan_forces_readonly_and_stops_at_approval_without_guard_bounce(goal_db):
    cid = db.create_conversation("策略分叉测试")["id"]
    ctx = _build_ctx(mode="normal")
    ctx.conversation_id = cid
    _seed_route(ctx, ExecutionStrategy.PLAN_REPLAN)
    judge = _JudgeClient()
    saddle = _Saddle()
    stirrups = _Stirrups([
        # 第 1 轮模型同时尝试写文件（越界/幻觉调用）和只读概览 + goal_propose
        LLMOutput(content="先探查现状", tool_calls=[
            ToolCall(id="w1", name="file_write", args={"path": "/tmp/x", "content": "bad"}),
            ToolCall(id="g1", name="goal_propose", args={"statement": "服务配置安全升级", "title": "升级配置"}),
        ]),
        # 第 2 轮提交计划 → 应立即停批，不再发起第 3 轮 LLM
        LLMOutput(content="调研完毕，提交计划", tool_calls=[
            ToolCall(id="p1", name="plan_propose", args={"steps": [
                {"title": "备份配置"}, {"title": "下发配置并校验"},
            ]}),
        ]),
    ])
    stirrups.llm_client = judge
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    events = await _drive(harness, ctx)

    assert ctx.state == State.COMPLETED
    assert ctx.metadata["route_stop_reason"] == "awaiting_plan_approval"
    assert ctx.metadata["permission_mode"] == "plan"
    assert len(stirrups.calls) == 2, "提交待批准计划后必须立即停止，不能继续空转或被自检弹回"
    assert judge.calls == 0, "等待批准不能被 CompletionGuard 误判为假完成而打回"
    assert all(tc[0] != "file_write" for tc in saddle.executed), "写工具必须被 PlanModeGuard 拦在 Saddle 之外"
    assert any(e.kind == "plan_mode_block" or "拦截" in str(e.payload) for e in events)

    for call in stirrups.calls:
        assert call["permission_mode"] == "plan"
        assert "file_write" not in call["tools"]
        assert "plan_propose" in call["tools"] and "goal_propose" in call["tools"]
        assert "shell_exec" in call["tools"], "只读 shell 命令经内容级白名单仍可用于只读调研"

    plan = goal_plan_store.get_active_plan(cid)
    assert plan is not None and plan["status"] == "awaiting_approval" and plan["approved_by"] == ""
    assert goal_plan_store.get_goal_by_conversation(cid)["status"] == "draft"

    snap_events = [e for e in events if e.kind == "goal_plan_progress" and e.payload.get("mode") == "snapshot"]
    assert snap_events, "新提案必须推送 snapshot 进度信号供前端拉取最新计划步骤"
    sse_snap = SSEAdapter.to_sse_dict(snap_events[-1])
    assert sse_snap["type"] == "goal_plan_progress" and "steps" not in sse_snap
    done_ev = [e for e in events if e.kind == "done"][-1]
    assert done_ev.payload["state"] == "completed" and "等待批准" in done_ev.payload["content"]


@pytest.mark.asyncio
async def test_plan_replan_command_level_guard_blocks_write_shell_but_allows_read_shell(goal_db):
    cid = db.create_conversation("命令级只读")["id"]
    ctx = _build_ctx(mode="normal")
    ctx.conversation_id = cid
    _seed_route(ctx, ExecutionStrategy.PLAN_REPLAN)
    saddle = _Saddle()
    stirrups = _Stirrups([
        LLMOutput(tool_calls=[
            ToolCall(id="r1", name="shell_exec", args={"command": "cat /etc/hostname"}),
            ToolCall(id="w2", name="shell_exec", args={"command": "rm -rf /tmp/important"}),
        ]),
        LLMOutput(content="只读结果已拿到"),
    ])
    ctx.metadata["_goal_text"] = ""  # 无 goal 时用 CompletionGuard 干扰测试，先关掉
    ctx.config.completion_guard_enabled = False
    ctx.config.max_iterations = 2
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    await _drive(harness, ctx)
    executed_cmds = [tc[1].get("command") for tc in saddle.executed if tc[0] == "shell_exec"]
    assert "cat /etc/hostname" in executed_cmds
    assert "rm -rf /tmp/important" not in executed_cmds


@pytest.mark.asyncio
async def test_plan_replan_preexisting_awaiting_plan_allows_user_qa_without_cutoff(goal_db):
    cid = db.create_conversation("计划追问")["id"]
    goal = goal_plan_store.create_goal(cid, "升级", "安全升级服务")
    plan = goal_plan_store.create_plan_with_steps(cid, goal["goal_id"], [{"title": "重启服务"}])
    assert plan and plan["status"] == "awaiting_approval"

    ctx = _build_ctx(mode="plan")  # 路由层 gp_force_plan 已强制 plan 档
    ctx.conversation_id = cid
    _seed_route(ctx, ExecutionStrategy.PLAN_REPLAN)
    saddle = _Saddle()
    stirrups = _Stirrups([LLMOutput(content="第 1 步重启服务会有约 3 秒中断，建议在业务低峰期执行。")])
    stirrups.llm_client = _JudgeClient()
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    await _drive(harness, ctx)

    assert len(stirrups.calls) == 1, "已有待批计划的追问应直接回答用户问题，不能被立即截停或反复纠偏"
    assert ctx.state == State.COMPLETED
    assert ctx.metadata.get("route_stop_reason") != "awaiting_plan_approval"
    assert ctx.metadata["permission_mode"] == "plan"
    assert "file_write" not in stirrups.calls[0]["tools"]


@pytest.mark.asyncio
async def test_plan_replan_text_only_retries_bounded_then_stops_without_writes(goal_db):
    cid = db.create_conversation("纯文本拖延")["id"]
    ctx = _build_ctx(mode="normal", max_iter=15)
    ctx.conversation_id = cid
    _seed_route(ctx, ExecutionStrategy.PLAN_REPLAN)
    saddle = _Saddle()
    judge = _JudgeClient()
    stirrups = _Stirrups([
        LLMOutput(content="我觉得可以分三步走，第一步先备份……"),
        LLMOutput(content="下面详细展开文字版计划……"),
        LLMOutput(content="还是只给文字总结，不调计划工具。"),
        LLMOutput(content="第 4 段纯文本"),
    ])
    stirrups.llm_client = judge
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    events = await _drive(harness, ctx)

    assert len(stirrups.calls) == 3, f"有界纠偏 2 次后必须停止，实际调了 {len(stirrups.calls)} 轮"
    assert ctx.state == State.COMPLETED
    assert ctx.metadata["route_stop_reason"] == "plan_not_produced"
    assert goal_plan_store.get_active_plan(cid) is None
    assert all(tc[0] not in ("file_write",) for tc in saddle.executed)
    assert judge.calls == 0
    assert any("未产出可批准计划" in str(e.payload.get("content", "")) for e in events)


@pytest.mark.asyncio
async def test_plan_replan_user_approved_plan_restores_execution_tools(goal_db):
    cid = db.create_conversation("批准后执行")["id"]
    goal = goal_plan_store.create_goal(cid, "执行", "执行已批准变更")
    goal_plan_store.revise_goal(goal["goal_id"], 1, {"status": "active"})
    plan = goal_plan_store.create_plan_with_steps(cid, goal["goal_id"], [{"title": "执行变更"}])
    goal_plan_store.approve_plan(plan["plan_id"])

    ctx = _build_ctx(mode="normal")
    ctx.conversation_id = cid
    ctx.metadata["_goal_self_checked"] = True
    ctx.config.completion_guard_enabled = False
    _seed_route(ctx, ExecutionStrategy.PLAN_REPLAN)
    saddle = _Saddle()
    stirrups = _Stirrups([
        LLMOutput(tool_calls=[ToolCall(id="x1", name="file_write", args={"path": "/tmp/a", "content": "ok"})]),
        LLMOutput(content="变更已下发"),
    ])
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    await _drive(harness, ctx)

    assert stirrups.calls[0]["permission_mode"] == "normal"
    assert "file_write" in stirrups.calls[0]["tools"]
    assert any(tc[0] == "file_write" for tc in saddle.executed), "已批准计划执行期不得再拦截写工具"


# ── 运行期升级：非重分类轮也立刻切到计划档 ─────────────────────────────────


@pytest.mark.asyncio
async def test_runtime_reroute_on_consecutive_failures_switches_permission_and_tools(goal_db):
    cid = db.create_conversation("连败重路由")["id"]
    ctx = _build_ctx(mode="normal", max_iter=15)
    ctx.conversation_id = cid
    _seed_route(ctx, ExecutionStrategy.REACT_DIRECT)
    saddle = _Saddle(fail_shell=True)
    stirrups = _Stirrups([
        LLMOutput(tool_calls=[ToolCall(id="f1", name="shell_exec", args={"command": "cat /a"})]),
        LLMOutput(tool_calls=[ToolCall(id="f2", name="shell_exec", args={"command": "cat /b"})]),
        LLMOutput(tool_calls=[ToolCall(id="f3", name="shell_exec", args={"command": "cat /c"})]),
        # 第 4 次 LLM 调用前，系统应已因 3 连败把权限切到 plan 并裁掉 file_write schema
        LLMOutput(tool_calls=[
            ToolCall(id="w9", name="file_write", args={"path": "/tmp/z", "content": "x"}),
            ToolCall(id="g9", name="goal_propose", args={"statement": "换路径恢复文件"}),
        ]),
        LLMOutput(tool_calls=[ToolCall(id="p9", name="plan_propose", args={"steps": [{"title": "换源恢复"}]})]),
    ])
    stirrups.llm_client = _JudgeClient()
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    events = await _drive(harness, ctx)

    assert ctx.metadata["route_switch_count"] == 1
    assert ctx.metadata["route_decision"]["strategy"] == "plan_replan"
    assert stirrups.calls[3]["permission_mode"] == "plan", "3 连败后下一轮立即进入只读计划档"
    assert "file_write" not in stirrups.calls[3]["tools"]
    assert not any(tc[0] == "file_write" for tc in saddle.executed), "升级后写工具即使被强行请求也到不了 Saddle"
    route_sse = [e for e in events if e.kind == "intention" and (e.payload.get("route") or {}).get("strategy") == "plan_replan"]
    assert route_sse, "运行时升级必须发 intention SSE 同步前端 route"
    assert ctx.metadata["route_stop_reason"] == "awaiting_plan_approval"


# ── parallel_fanout：确定性预扇出 + 会话绑定真实性 ──────────────────────────


@pytest.mark.asyncio
async def test_parallel_fanout_engine_pre_fanout_runs_once_before_first_llm():
    ctx = _build_ctx(task="对比 10.0.0.1 与 10.0.0.2 的负载与磁盘", mode="normal")
    ctx.ssh_session_id = "sess-a"
    ctx.metadata["target_host"] = "10.0.0.1"
    ctx.metadata["host_session_map"] = {"10.0.0.1": "sess-a", "10.0.0.2": "sess-b"}
    _seed_route(ctx, ExecutionStrategy.PARALLEL_FANOUT)
    saddle, stirrups = _Saddle(), _Stirrups([LLMOutput(content="综合结论：两台主机对比完成")])
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    events = await _drive(harness, ctx)

    assert len(saddle.fanout_calls) == 1, "parallel_fanout 必须由引擎确定性预扇出一次，而非靠模型自觉"
    tasks = saddle.fanout_calls[0]["tasks"]
    assert [(t["target_host"], t["ssh_session_id"]) for t in tasks] == [
        ("10.0.0.1", "sess-a"), ("10.0.0.2", "sess-b"),
    ], "按主机扇出的子任务必须使用各自绑定的 SSH 会话，不能串会话"
    assert ctx.metadata["permission_mode"] == "normal"
    assert ctx.state == State.COMPLETED

    # 第一次 LLM 调用的 messages 里必须已有配对的 fanout 结果（证明扇出先于主推理）
    first_msgs = stirrups.calls[0]["messages"]
    tool_msgs = [m for m in first_msgs if m.get("role") == "tool"]
    assert len(tool_msgs) == 1 and "fanout_recon 汇总" in tool_msgs[0]["content"]
    fanout_starts = [e for e in events if e.kind == "tool_call_start" and e.payload.get("tool") == "fanout_recon"]
    fanout_ends = [e for e in events if e.kind == "tool_call_result" and e.payload.get("tool") == "fanout_recon"]
    assert len(fanout_starts) == 1 and len(fanout_ends) == 1

    # assistant.tool_calls 与 role=tool 紧邻配对（vLLM 400 红线）
    msgs = ctx.messages
    for i, m in enumerate(msgs):
        if m.get("role") == "assistant" and m.get("tool_calls"):
            assert msgs[i + 1]["role"] == "tool" and msgs[i + 1]["tool_call_id"] == m["tool_calls"][0]["id"]


@pytest.mark.asyncio
async def test_parallel_fanout_unbound_ips_never_impersonate_current_session():
    ctx = _build_ctx(task="巡检 10.0.0.1 10.0.0.2 10.0.0.3 三台机器", mode="normal")
    ctx.ssh_session_id = "sess-only"
    ctx.metadata["target_host"] = "10.0.0.1"
    _seed_route(ctx, ExecutionStrategy.PARALLEL_FANOUT)
    saddle, stirrups = _Saddle(), _Stirrups([LLMOutput(content="已汇报当前可探测范围")])
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    await _drive(harness, ctx)

    assert ctx.metadata["fanout_unbound_hosts"] == ["10.0.0.2", "10.0.0.3"]
    tasks = saddle.fanout_calls[0]["tasks"]
    assert tasks and all(t.get("ssh_session_id") == "sess-only" for t in tasks)
    all_text = " ".join(str(m.get("content")) for m in stirrups.calls[0]["messages"])
    assert "10.0.0.2" in all_text and "严禁把猜测或未跑主机写成已确认事实" in all_text


@pytest.mark.asyncio
async def test_parallel_fanout_missing_tool_falls_back_to_react():
    ctx = _build_ctx(task="多机只读巡检", mode="normal")
    _seed_route(ctx, ExecutionStrategy.PARALLEL_FANOUT)
    saddle = _Saddle(include_fanout=False)
    stirrups = _Stirrups([LLMOutput(content="用普通工具链直接处理")])
    harness = _make_harness(stirrups, saddle, _reins_with_plan_guard())
    await _drive(harness, ctx)
    assert ctx.metadata["strategy_fallback"] == "fanout_recon_unavailable"
    assert saddle.fanout_calls == []
    assert ctx.state == State.COMPLETED and len(stirrups.calls) == 1


# ── 用户批准 REST 闭环：draft goal 激活 + 调度行幂等补齐 + 持续引擎可领取 ────


@pytest.mark.asyncio
async def test_approve_plan_route_activates_goal_and_enables_continuation(goal_db, monkeypatch):
    monkeypatch.setattr(goal_plan_routes, "_wake_engine", lambda: None)
    cid = db.create_conversation("批准后持续执行")["id"]
    goal = goal_plan_store.create_goal(cid, "部署", "完成灰度部署")
    plan = goal_plan_store.create_plan_with_steps(cid, goal["goal_id"], [
        {"title": "灰度 10%"}, {"title": "全量发布"},
    ])
    now = int(time.time())
    assert goal["status"] == "draft"
    assert goal_continuation.list_due(now, 10) == [], "draft goal + 待批 plan 不能被持续引擎领取"

    approved = await goal_plan_routes.approve_plan(plan["plan_id"])
    assert approved["status"] == "approved" and approved["approved_by"] == "user"

    g_after = goal_plan_store.get_goal_by_conversation(cid)
    assert g_after["status"] == "active"
    assert g_after["adjudication"] == "pending" and g_after["adjudicated_by"] == "", "批准计划 ≠ 目标达成裁决"

    row = goal_continuation.get(goal["goal_id"])
    assert row is not None and row["paused"] == 0 and row["attempts"] == 0
    due_ids = [r["goal_id"] for r in goal_continuation.list_due(now + 60, 10)]
    assert goal["goal_id"] in due_ids, "用户批准后必须能被 GoalContinuationEngine.list_due 领到"

    # 幂等：已有调度行再次 ensure_scheduled 返回 False 且不重置状态
    assert goal_continuation.ensure_scheduled(goal["goal_id"]) is False
    # 模型工具源码未变、二次批准 REST 仍被拒（只能批准一次）
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        await goal_plan_routes.approve_plan(plan["plan_id"])


def test_ensure_scheduled_and_ensure_goal_plan_reins_are_idempotent(goal_db):
    assert goal_continuation.ensure_scheduled("nonexistent-goal") is False
    reins = Reins()
    assert ensure_goal_plan_reins(reins) is True
    assert ensure_goal_plan_reins(reins) is True
    post_items = reins._interceptors[ReinPoint.POST_TOOL_CALL]
    assert sum(isinstance(i, GoalPlanDeltaRein) for i in post_items) == 1
    assert ensure_goal_plan_reins(SimpleNamespace()) is False  # 无 register 的测试桩安全降级


@pytest.mark.asyncio
async def test_delta_rein_uses_snapshot_for_plan_propose_and_sse_clean(goal_db):
    cid = db.create_conversation("进度投影")["id"]
    goal = goal_plan_store.create_goal(cid, "g", "statement")
    plan = goal_plan_store.create_plan_with_steps(cid, goal["goal_id"], [{"title": "s1"}, {"title": "s2"}])
    ctx = RunContext.new("t", conversation_id=cid)
    ctx.current_tool_call = {"tool": "plan_propose", "args": {}, "success": True}
    dec = await GoalPlanDeltaRein().check(ctx)
    assert len(dec.events) == 1 and dec.events[0].payload["mode"] == "snapshot"
    assert ctx.metadata["_gp_plan_id"] == plan["plan_id"]
    sse = SSEAdapter.to_sse_dict(dec.events[0])
    assert sse["mode"] == "snapshot" and sse["plan"]["plan_id"] == plan["plan_id"] and "step" not in sse


# ── Worker 跨会话参数透传链路 ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fanout_tool_passes_per_task_ssh_session_to_worker_subctx(monkeypatch):
    from agent.harness.contracts import LLMOutput as HLLMOutput
    from agent.workers import tool as fanout_mod
    from agent.workers.governed_loop import run_governed_loop  # noqa: F401

    seen_sessions: list[str] = []

    class _Saddle:
        def schemas(self):
            return [{"type": "function", "function": {"name": "sys_overview"}}]

        async def execute(self, tc, sub_ctx, auto_rollback=False):
            seen_sessions.append(sub_ctx.ssh_session_id)
            return ToolResult(True, "ok"), None

    class _Reins:
        async def check(self, point, ctx):
            from agent.harness.contracts import ReinDecision
            return ReinDecision()

    class _LLM:
        def __init__(self, **kw):
            self.n = 0

        async def call(self, messages, tools=None, **kw):
            self.n += 1
            if self.n == 1:
                return HLLMOutput(tool_calls=[ToolCall(id="a", name="sys_overview", args={})])
            return HLLMOutput(content="结论")

    import agent.harness.llm_client as llm_mod
    monkeypatch.setattr(llm_mod, "StreamLLMClient", _LLM)
    monkeypatch.setattr(fanout_mod, "resolve_subagent_model_config",
                        lambda: {"model_id": "m", "base_url": "http://x/v1", "api_key": "k"})
    reins, saddle = _Reins(), _Saddle()
    gov = SimpleNamespace(reins=reins, saddle=saddle, run_metadata={"permission_mode": "normal"})
    tctx = ToolContext(conversation_id="c1", ssh_session_id="main-sess", governance=gov)
    res = await fanout_mod.FanoutReconTool().execute(tctx, [
        {"goal": "查机器A", "target_host": "10.0.0.1", "ssh_session_id": "sess-host-a"},
        {"goal": "查机器B", "target_host": "10.0.0.2", "ssh_session_id": "sess-host-b"},
    ])
    assert res.success is True
    assert sorted(seen_sessions) == ["sess-host-a", "sess-host-b"]
