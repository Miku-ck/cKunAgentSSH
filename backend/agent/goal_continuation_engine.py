"""跨会话 Goal 持续推进：只执行用户已批准计划，永不打裁决 Goal。"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import database as db
from agent.headless_run import run_headless_once
from agent.run_cleanup import cleanup_terminal_safe_point
from db import goal_continuation, goal_plan_store
from db._util import _new_id
from routes._goal_plan_setup import load_goal_plan_state

logger = logging.getLogger(__name__)

# 单次自动推进（一次 headless run）的 token 硬上限（T2）：此前只靠 max_iterations=8
# 隐含约束，上下文大时仍可单轮烧出可观 token；触顶由 CostBudgetRein 终止并落
# stop_reason='budget' 暂停（用户可手动 resume），不触发自动重规划。
GOAL_ATTEMPT_MAX_TOKENS = 200_000


def _fingerprint(snapshot: dict[str, Any]) -> str:
    goal = snapshot.get("goal") or {}
    plan = snapshot.get("plan") or {}
    steps = snapshot.get("steps") or []
    return json.dumps({
        "goal_version": goal.get("version"),
        "plan_id": plan.get("plan_id"),
        "plan_version": plan.get("version"),
        "steps": [{key: step.get(key) for key in (
            "step_id", "status", "evidence", "blocked_reason", "updated_at",
        )} for step in steps],
    }, ensure_ascii=False, sort_keys=True)


def _has_open_steps(snapshot: dict[str, Any]) -> bool:
    return any(step.get("status") in ("pending", "in_progress", "blocked")
               for step in snapshot.get("steps") or [])


def auto_replan_trigger_reason(
    after: dict[str, Any], *, progressed: bool, prev_no_progress: int,
    stop_reason: str, enabled: bool,
) -> str:
    """纯函数：判断是否应触发自动重规划提案（审批/人工求助/计划已完成时不抢跑）。"""
    if not enabled or progressed or stop_reason:
        return ""
    if not _has_open_steps(after):
        return ""
    steps = after.get("steps") or []
    blocked = sum(1 for s in steps if s.get("status") == "blocked")
    no_progress_next = prev_no_progress + 1
    if blocked > 0:
        return f"存在 {blocked} 个受阻步骤且本轮无进展"
    if no_progress_next >= 2:
        return f"连续 {no_progress_next} 轮推进计划指纹无变化"
    return ""


class GoalContinuationEngine:
    """短轮询 + SQLite 租约；无进展或权限阻塞时暂停等用户处理。"""

    def __init__(self, poll_seconds: int = 60) -> None:
        self.poll_seconds = max(5, poll_seconds)
        self._task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._running_conversations: set[str] = set()
        # 用户批准/恢复/重置后立即唤醒 tick，不必干等下一轮 poll_seconds（默认 60s）
        self._wake_event = asyncio.Event()

    def ensure_started(self) -> None:
        if self._task is None or self._task.done():
            from agent.replan_service import resolve_replan_budgets
            logger.info("Goal 持续推进启动：poll=%ds 自动重规划预算=%s",
                        self.poll_seconds, resolve_replan_budgets())
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def notify_changed(self) -> None:
        """用户侧变更后唤醒轮询循环立即执行下一轮 tick（幂等，可在事件循环内同步调用）。"""
        self._wake_event.set()

    async def _wait_next_tick(self) -> None:
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=self.poll_seconds)
        except asyncio.TimeoutError:
            # 常规轮询节拍到期，不是异常降级
            return
        self._wake_event.clear()

    async def _run_loop(self) -> None:
        while True:
            try:
                await self.tick_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Goal 持续推进 tick 失败", exc_info=True)
            await self._wait_next_tick()

    async def tick_once(self) -> int:
        now = int(time.time())
        candidates = await asyncio.to_thread(goal_continuation.list_due, now, 10)
        scheduled = 0
        for candidate in candidates:
            cid = str(candidate["conversation_id"])
            if cid in self._running_conversations:
                continue
            self._running_conversations.add(cid)
            task = asyncio.create_task(self._execute(candidate))
            self._tasks.add(task)
            task.add_done_callback(self._task_finished)
            task.add_done_callback(lambda _task, key=cid: self._running_conversations.discard(key))
            scheduled += 1
        return scheduled

    def _task_finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("Goal 持续推进任务异常", exc_info=task.exception())

    async def _execute(self, candidate: dict[str, Any]) -> None:
        from routes.agent import (
            _acquire_global_run_slot, _acquire_run_slot,
            _release_global_run_slot_sync, _release_run_slot_sync,
        )

        goal_id = str(candidate["goal_id"])
        cid = str(candidate["conversation_id"])
        now = int(time.time())
        claimed = await asyncio.to_thread(
            goal_continuation.claim, goal_id, now=now, interval=self.poll_seconds,
        )
        if claimed is None:
            return
        run_id = ""
        global_held = False
        run_held = False
        try:
            snapshot = await asyncio.to_thread(goal_plan_store.get_snapshot, cid)
            goal = snapshot.get("goal") or {}
            plan = snapshot.get("plan") or {}
            if (goal.get("status") != "active" or plan.get("plan_id") != candidate["plan_id"]
                    or plan.get("status") not in ("approved", "active") or not _has_open_steps(snapshot)):
                await asyncio.to_thread(
                    goal_continuation.finish, goal_id,
                    expected_attempt=claimed["attempts"], fingerprint="", progressed=False,
                    next_run_at=now + self.poll_seconds, stop_reason="plan_changed",
                )
                return
            before = _fingerprint(snapshot)
            if not await _acquire_global_run_slot():
                await asyncio.to_thread(
                    goal_continuation.finish, goal_id,
                    expected_attempt=claimed["attempts"], fingerprint=before, progressed=False,
                    next_run_at=now + self.poll_seconds,
                    resumed_by_user=bool(claimed.get("resumed_by_user")),
                )
                return
            global_held = True
            run_id = f"goal-{_new_id()}"
            conflict = await _acquire_run_slot(cid, run_id)
            if conflict not in (None, False):
                await asyncio.to_thread(
                    goal_continuation.finish, goal_id,
                    expected_attempt=claimed["attempts"], fingerprint=before, progressed=False,
                    next_run_at=now + self.poll_seconds,
                    resumed_by_user=bool(claimed.get("resumed_by_user")),
                )
                return
            run_held = True
            await asyncio.to_thread(
                db.create_agent_run, run_id, cid, str(goal.get("statement") or "继续推进目标"),
                max_iterations=8, mode="goal",
            )
            await asyncio.to_thread(db.update_conversation_status, cid, "in_progress")
            state = load_goal_plan_state(cid)
            if not state.get("injection") or state.get("force_plan"):
                raise RuntimeError("Goal 计划上下文不可用或尚未批准，拒绝无人值守执行")
            prompt = (state["injection"] + "\n\n[跨会话持续推进]\n"
                      "接续当前已批准计划，只推进确有把握的步骤；完成后附证据。"
                      "目标是否达成由用户裁决，禁止自行宣告 achieved。")
            await asyncio.to_thread(
                db.add_message, cid, "user", "[系统] 自动接续已批准目标计划。", run_id=run_id,
            )
            history = await asyncio.to_thread(db.get_recent_messages, cid, 20)
            result = await run_headless_once(
                task=str(goal.get("statement") or "继续推进当前目标计划"),
                run_id=run_id, conversation_id=cid, max_iterations=8,
                system_prompt=prompt, history=history, log_tag=f"goal:{goal_id}",
                max_total_tokens=GOAL_ATTEMPT_MAX_TOKENS,
            )
            status = result.state if result.state in (
                "completed", "failed", "human_help", "max_reached", "cancelled",
            ) else "failed"
            if result.permission_requested:
                status = "human_help"
            cost = getattr(result, "cost", None) or {}
            iterations = max(0, int(getattr(result, "iterations", 0) or 0))
            await asyncio.to_thread(
                db.update_agent_run, run_id, status,
                iteration=iterations,
                total_tokens=int(cost.get("total_tokens") or 0),
                prompt_tokens=int(cost.get("prompt_tokens") or 0),
                completion_tokens=int(cost.get("completion_tokens") or 0),
                cost_usd=float(cost.get("cost_usd") or 0.0),
                tool_call_count=int(cost.get("tool_call_count") or 0),
                duration_ms=int(cost.get("duration_ms") or 0),
            )
            budget_stopped = bool(getattr(result, "budget_exceeded", False))
            reply_text = result.content or result.error or (
                "本次自动推进因需要人工审批/授权已暂停，请在界面处理后再恢复自动推进。"
                if result.permission_requested else (
                    "本次自动推进触及单次 token 预算上限，已暂停后续自动执行；可手动恢复后继续。"
                    if budget_stopped else ""
                )
            )
            if reply_text:
                await asyncio.to_thread(
                    db.add_message, cid, "assistant", reply_text,
                    run_id=run_id, agent_trace={"status": status, "currentState": "goal_continuation"},
                )
            await asyncio.to_thread(db.update_conversation_status, cid, "completed")
            await asyncio.to_thread(cleanup_terminal_safe_point, run_id, status)
            after = await asyncio.to_thread(goal_plan_store.get_snapshot, cid)
            progressed = _fingerprint(after) != before
            stop_reason = "budget" if budget_stopped else (
                "permission" if result.permission_requested else (
                    "human_help" if status == "human_help" else
                    "steps_complete" if not _has_open_steps(after) else ""
                )
            )
            from config import settings as _app_settings
            replan_reason = auto_replan_trigger_reason(
                after, progressed=progressed,
                prev_no_progress=int(claimed.get("no_progress") or 0),
                stop_reason=stop_reason,
                enabled=bool(getattr(_app_settings, "agent_auto_replan_enabled", False)),
            )
            if replan_reason:
                from agent import replan_service
                exhausted = await asyncio.to_thread(
                    replan_service.replan_budget_exhausted, goal_id)
                stop_reason = "awaiting_replan_approval"
                if exhausted:
                    stop_reason = await asyncio.to_thread(
                        replan_service.replan_block_reason, goal_id)
                await asyncio.to_thread(
                    goal_continuation.finish, goal_id,
                    expected_attempt=claimed["attempts"], fingerprint=_fingerprint(after),
                    progressed=progressed, next_run_at=int(time.time()) + self.poll_seconds,
                    stop_reason=stop_reason,
                    resumed_by_user=bool(claimed.get("resumed_by_user")),
                )
                if not exhausted:
                    # 暂停态已落库（paused=1），提案期间 list_due 不会再捞起本目标；
                    # 提案失败时把原因从「待批准」纠正为 replan_failed，避免界面误导（无提案却显示待批）
                    proposal = None
                    try:
                        proposal = await replan_service.propose_replan(
                            cid, goal_id, str(after["plan"]["plan_id"]), replan_reason)
                    except Exception as e:
                        logger.warning("Goal 自动重规划提案异常（保持暂停）goal=%s: %s", goal_id, e)
                    if proposal is None:
                        await asyncio.to_thread(
                            goal_continuation.set_stop_reason, goal_id, "replan_failed")
                return
            await asyncio.to_thread(
                goal_continuation.finish, goal_id,
                expected_attempt=claimed["attempts"], fingerprint=_fingerprint(after),
                progressed=progressed, next_run_at=int(time.time()) + self.poll_seconds,
                stop_reason=stop_reason,
            )
        except asyncio.CancelledError:
            if run_id:
                await asyncio.to_thread(db.update_agent_run, run_id, "cancelled")
                await asyncio.to_thread(db.update_conversation_status, cid, "completed")
                await asyncio.to_thread(cleanup_terminal_safe_point, run_id, "cancelled")
                await asyncio.to_thread(
                    goal_continuation.finish, goal_id,
                    expected_attempt=claimed["attempts"], fingerprint="", progressed=False,
                    next_run_at=int(time.time()) + self.poll_seconds,
                )
            raise
        except Exception:
            logger.exception("Goal 自动推进失败 goal=%s", goal_id)
            if run_id:
                await asyncio.to_thread(db.update_agent_run, run_id, "human_help")
                await asyncio.to_thread(db.update_conversation_status, cid, "completed")
                await asyncio.to_thread(cleanup_terminal_safe_point, run_id, "human_help")
            await asyncio.to_thread(
                goal_continuation.finish, goal_id,
                expected_attempt=claimed["attempts"], fingerprint="", progressed=False,
                next_run_at=int(time.time()) + self.poll_seconds,
                stop_reason="human_help",
            )
        finally:
            if run_held:
                _release_run_slot_sync(cid, run_id)
            if global_held:
                _release_global_run_slot_sync()


_engine: GoalContinuationEngine | None = None


def get_goal_continuation_engine() -> GoalContinuationEngine:
    global _engine
    if _engine is None:
        _engine = GoalContinuationEngine()
    return _engine


def notify_goal_continuation_changed() -> None:
    """REST 入口通知：引擎已启动则立即唤醒；未启动则不为此单独建实例。"""
    if _engine is not None:
        _engine.notify_changed()
