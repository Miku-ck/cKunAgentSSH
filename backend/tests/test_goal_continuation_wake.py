"""Goal 持续推进即时唤醒（M1-1）— 批准/恢复/重置/放弃后不再干等整轮轮询间隔。"""
from __future__ import annotations

import asyncio

import pytest

from agent.goal_continuation_engine import GoalContinuationEngine
from db import goal_continuation, goal_plan_store
from routes import goal_plan as goal_plan_routes


@pytest.mark.asyncio
async def test_notify_changed_wakes_loop_immediately():
    engine = GoalContinuationEngine(poll_seconds=3600)
    ticks: list[float] = []

    async def fake_tick() -> int:
        ticks.append(asyncio.get_running_loop().time())
        return 0

    engine.tick_once = fake_tick  # type: ignore[method-assign]
    engine.ensure_started()
    try:
        await asyncio.sleep(0.05)
        assert len(ticks) == 1  # 首轮立即执行完，随后睡在 3600s 等待上

        engine.notify_changed()
        await asyncio.sleep(0.05)
        assert len(ticks) == 2
        assert ticks[1] - ticks[0] < 1.0  # 远小于 poll_seconds
    finally:
        await engine.stop()
    assert engine._task is not None and engine._task.cancelled()


@pytest.mark.asyncio
async def test_stop_while_parked_on_wake_event_returns_cleanly():
    engine = GoalContinuationEngine(poll_seconds=3600)
    engine.ensure_started()
    await asyncio.sleep(0.02)
    await asyncio.wait_for(engine.stop(), timeout=2.0)


@pytest.mark.asyncio
async def test_rest_gate_mutations_notify_engine(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(goal_plan_routes, "_wake_engine", lambda: calls.append("wake"))

    monkeypatch.setattr(goal_plan_store, "approve_plan",
                        lambda pid: {"plan_id": pid, "goal_id": "g1"})
    activated: list[str] = []
    monkeypatch.setattr(
        goal_plan_routes, "_activate_approved_goal_plan",
        lambda plan: activated.append(plan["goal_id"]))
    monkeypatch.setattr(goal_continuation, "resume", lambda gid: True)
    grants: list[str] = []
    import agent.replan_service as replan_service
    monkeypatch.setattr(replan_service, "grant_user_resume_quota",
                        lambda gid: grants.append(gid) or {"goal_id": gid})
    monkeypatch.setattr(replan_service, "refresh_proposal_diff_for_plan", lambda pid: None)
    await goal_plan_routes.approve_plan("p1")
    await goal_plan_routes.resume_goal_continuation("g1")
    assert grants == ["g1"]  # 用户手动恢复路由触发额度宽限；approve_plan 不消耗宽限
    assert activated == ["g1"]

    monkeypatch.setattr(goal_plan_store, "get_plan", lambda pid: {"plan_id": pid})
    monkeypatch.setattr(goal_plan_store, "supersede_plan", lambda pid: True)
    monkeypatch.setattr(goal_plan_store, "get_steps", lambda pid: [])
    await goal_plan_routes.replan_plan("p1")
    monkeypatch.setattr(goal_plan_store, "abandon_plan", lambda pid: True)
    await goal_plan_routes.abandon_plan("p1")

    assert len(calls) == 4
