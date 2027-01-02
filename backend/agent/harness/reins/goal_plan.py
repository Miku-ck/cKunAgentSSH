"""goal/plan 进度 Rein — 全量 snapshot 事件与当前步骤轻量上下文注入。

挂载：harness 装配对有 conversation_id 的 run 统一注册三个挂点（无 goal/plan
时返回空决策，不打扰普通对话），**不进** defaults.py 默认装配清单
（test_plan_mode 的默认优先级守卫不受影响）。priority=4，避开权限/守卫拦截器。

行为边界：
- 永不拦截：三个挂点都返回非 intercepted 的 ReinDecision，事件放 decision.events；
- kind="goal_plan_progress" 字面量只出现在本文件，被
  test_trace_projection_keys 源码扫描守卫；
- 进度事件一律携带全量 `{mode: "snapshot", goal, plan, steps, progress}`，前端整体
  替换 steps，彻底消除单步 delta 漏步与进度和实际脱节；
- store 读取失败降级为空决策（进度可见性是增强，不是正确性前提）。
"""
from __future__ import annotations

import logging
from typing import Any

from ..contracts import ReinDecision, ReinPoint, RunContext, TraceEvent

logger = logging.getLogger(__name__)

_PROGRESS_KIND = "goal_plan_progress"  # 字面量：三处同源守卫依赖它
_PRIORITY = 4


def _load_snapshot(conversation_id: str) -> dict[str, Any] | None:
    """读会话快照；无 goal 且无 plan 或读取失败返回 None。"""
    if not conversation_id:
        return None
    try:
        from db import goal_plan_store
        snap = goal_plan_store.get_snapshot(conversation_id)
    except Exception as e:  # 进度可见性是增强：存储故障不影响 run
        logger.debug("[goal_plan] Rein 快照读取失败（跳过）: %s", e)
        return None
    if snap.get("goal") is None and snap.get("plan") is None:
        return None
    return snap


def _progress_event(ctx: RunContext, snap: dict[str, Any]) -> TraceEvent:
    """构造全量进度事件（steps 内含 ordinal / status / evidence / activity）。"""
    payload: dict[str, Any] = {
        "mode": "snapshot",
        "goal": snap.get("goal"),
        "plan": snap.get("plan"),
        "plan_steps": snap.get("steps") or [],
        "progress": snap.get("progress"),
    }
    return TraceEvent(
        kind=_PROGRESS_KIND,
        source="reins.goal_plan",
        run_id=ctx.run_id,
        iteration=ctx.iteration,
        payload=payload,
    )


class GoalPlanSnapshotRein:
    """AGENT_START：向前端对齐一次服务端真值（整体替换前端快照）。"""

    point = ReinPoint.AGENT_START
    priority = _PRIORITY

    async def check(self, ctx: RunContext) -> ReinDecision:
        snap = _load_snapshot(ctx.conversation_id)
        if snap is None:
            return ReinDecision()
        return ReinDecision(events=[_progress_event(ctx, snap)])


class GoalPlanDeltaRein:
    """POST_TOOL_CALL：计划/目标工具或工具观测变化后推全量进度快照并落 activity。"""

    point = ReinPoint.POST_TOOL_CALL
    priority = _PRIORITY

    async def check(self, ctx: RunContext) -> ReinDecision:
        from agent.plan_progress import sync_plan_progress

        tool = str((ctx.active_tool_call or {}).get("tool") or "")
        force = tool in ("plan_write", "plan_step", "goal_propose")
        meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
        if not force and not meta.get("_plan_dirty") and not meta.get("_plan_obs_buf"):
            return ReinDecision()
        snap = await sync_plan_progress(ctx, force=force)
        if snap is None:
            snap = _load_snapshot(ctx.conversation_id)
        if snap is None:
            return ReinDecision()
        goal, plan = snap.get("goal") or {}, snap.get("plan") or {}
        if goal.get("goal_id"):
            meta["_gp_goal_id"] = goal["goal_id"]
            if not meta.get("_goal_text"):
                meta["_goal_text"] = goal.get("statement") or ""
        if plan.get("plan_id"):
            meta["_gp_plan_id"] = plan["plan_id"]
            meta["_gp_plan_version"] = int(plan.get("version") or 0)
        return ReinDecision(events=[_progress_event(ctx, snap)])


def build_snapshot_event(ctx: RunContext) -> TraceEvent | None:
    """构造一次全量 snapshot 事件（供策略引擎停批说明搭车，无 goal/plan 时 None）。"""
    snap = _load_snapshot(ctx.conversation_id)
    return _progress_event(ctx, snap) if snap is not None else None


class GoalPlanStepContextRein:
    """PRE_ITERATION：活动执行计划时注入当前进行中步骤序号+标题（不带 UUID，不累积）。"""

    point = ReinPoint.PRE_ITERATION
    priority = _PRIORITY

    async def check(self, ctx: RunContext) -> ReinDecision:
        meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
        if not (meta.get("plan_active_turn") or meta.get("_plan_touched_in_run")):
            return ReinDecision()
        snap = _load_snapshot(ctx.conversation_id)
        if snap is None or (snap.get("plan") or {}).get("status") not in ("active", "approved"):
            return ReinDecision()
        steps: list[dict[str, Any]] = snap.get("steps") or []
        current = next((s for s in steps if s.get("status") == "in_progress"), None)
        if current is None:
            return ReinDecision()
        no = current["ordinal"]
        content = (
            f"[当前步骤] 第 {no} 步「{current['title']}」。"
            f"完成后调用 plan_step(step_no={no}, to_status=\"completed\")（证据自动汇总）；"
            f"受阻调用 plan_step(step_no={no}, to_status=\"blocked\", note=\"原因\")。"
        )
        return ReinDecision(inject_messages=[{"role": "user", "content": content}])
