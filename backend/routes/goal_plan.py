"""goal/plan 结构化 REST — 用户侧唯一入口（读 + 裁决 / 批准 / 重规划 / 放弃）。

与模型侧的分工（口径单一）：
- 写内容的三个入口在 agent/tools/builtin/goal_plan_tools.py（模型工具）；
- 本模块是**用户侧**：任何改变门状态的端点都只服务前端显式动作，
  approved_by / adjudicated_by 恒为 'user'（服务端硬置，不信任请求体）；
- 步骤状态跃迁**不走 REST** —— 只由模型 step_transition 经 FSM 校验；
- 读取失败降级为空快照，绝不抛（渲染不该被存储故障拖垮）。
"""
import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from db import goal_continuation, goal_plan_store

logger = logging.getLogger(__name__)
router = APIRouter()


class GoalCreateRequest(BaseModel):
    conversation_id: str = Field(..., min_length=1)
    title: str = Field(default="", max_length=60)
    statement: str = Field(..., min_length=1, max_length=2000)
    context: str = Field(default="", max_length=2000)
    criteria: list[str] = Field(default_factory=list, max_length=10)


class GoalReviseRequest(BaseModel):
    expected_version: int = Field(..., ge=1)
    title: Optional[str] = Field(default=None, max_length=60)
    statement: Optional[str] = Field(default=None, max_length=2000)
    context: Optional[str] = Field(default=None, max_length=2000)
    criteria: Optional[list[str]] = Field(default=None, max_length=10)
    status: Optional[str] = None


class GoalAdjudicateRequest(BaseModel):
    adjudication: str
    achieved: bool = False


class PlanStepInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    detail: str = Field(default="", max_length=1000)


class PlanStepsRequest(BaseModel):
    steps: list[PlanStepInput] = Field(..., min_length=1, max_length=30)


def _wake_engine() -> None:
    """局部 import 避免模块加载期循环依赖；唤醒失败不阻断已落库的门状态变更。"""
    from agent.goal_continuation_engine import notify_goal_continuation_changed
    notify_goal_continuation_changed()


def _activate_approved_goal_plan(plan: dict) -> None:
    """用户批准计划后接通自动推进：草案目标转 active（不动裁决）+ 确保调度行存在。

    背景：GoalContinuationEngine.list_due 要求 goal.status='active'，而模型提案
    建出的 goal 初值是 draft、approve_plan 只改 plan 状态。此处只在用户显式批准
    计划后把 draft goal 推进到 active，adjudication/adjudicated_by/achieved 一律不动；
    子步骤失败只告警，不推翻已落库的批准事实。
    """
    goal_id = str(plan.get("goal_id") or "")
    if not goal_id:
        return
    try:
        goal = goal_plan_store.get_goal_by_conversation(
            str(plan.get("conversation_id") or ""))
        if goal is not None and goal.get("status") == "draft":
            revised = goal_plan_store.revise_goal(
                goal_id, int(goal["version"]), {"status": "active"})
            if revised is None:
                logger.warning("[goal_plan] 目标激活版本冲突 goal=%s（保持原状态）", goal_id)
    except Exception as e:  # noqa: BLE001 — 激活增强失败不推翻已批准事实
        logger.warning("[goal_plan] 批准后激活目标失败 goal=%s: %s", goal_id, e)
    try:
        goal_continuation.ensure_scheduled(goal_id)
        goal_continuation.resume(goal_id)
    except Exception as e:  # noqa: BLE001 — 调度补齐失败只告警
        logger.warning("[goal_plan] 补齐目标自动推进调度失败 goal=%s: %s", goal_id, e)


def _criteria_payload(raw: Optional[list[str]]) -> list[dict]:
    return [
        {"id": f"c{i}", "text": (text or "").strip()[:200],
         "met": False, "evidence": ""}
        for i, text in enumerate(raw or [], start=1)
        if (text or "").strip()
    ]


@router.get("/goal-plan/state")
async def get_goal_plan_state(conversation_id: str = ""):
    """会话级快照（goal + 活动 plan + steps + 进度 + 最新自动修订提案 + 自动推进调度态）。

    replan_proposal 只在路由层附加、不写进 store.get_snapshot，避免影响引擎
    指纹比对与 run 装配；前端凭 new_plan_id == plan.plan_id 判断是否展示 diff。
    continuation 同样只读附加：前端据此判断「计划批准后后台是否还会推进」，
    决定是否为后台消息轮询回显（无活跃调度时不做无谓轮询）。
    """
    snap = await asyncio.to_thread(goal_plan_store.get_snapshot, conversation_id or "")
    from agent.replan_service import latest_proposal_for_frontend
    snap["replan_proposal"] = await asyncio.to_thread(
        latest_proposal_for_frontend, conversation_id or "")
    goal = snap.get("goal") or {}
    goal_id = str(goal.get("goal_id") or "")
    cont = await asyncio.to_thread(goal_continuation.get, goal_id) if goal_id else None
    snap["continuation"] = None if cont is None else {
        "paused": bool(cont.get("paused")),
        "stop_reason": str(cont.get("stop_reason") or ""),
        "attempts": int(cont.get("attempts") or 0),
        "no_progress": int(cont.get("no_progress") or 0),
        "next_run_at": int(cont.get("next_run_at") or 0),
        "last_attempt_at": int(cont.get("last_attempt_at") or 0),
    }
    return snap


@router.post("/goal-plan/goal")
async def create_goal(req: GoalCreateRequest):
    goal = await asyncio.to_thread(
        goal_plan_store.create_goal,
        req.conversation_id, req.title, req.statement,
        req.context, _criteria_payload(req.criteria), "user",
    )
    if goal is None:
        raise HTTPException(status_code=409, detail="该会话已存在目标，请走修订入口")
    return goal


@router.post("/goal-plan/goal/{goal_id}/revise")
async def revise_goal(goal_id: str, req: GoalReviseRequest):
    patch: dict = {}
    for field in ("title", "statement", "context", "status"):
        value = getattr(req, field)
        if value is not None:
            patch[field] = value
    if req.criteria is not None:
        patch["criteria"] = _criteria_payload(req.criteria)
    goal = await asyncio.to_thread(
        goal_plan_store.revise_goal, goal_id, req.expected_version, patch)
    if goal is None:
        raise HTTPException(
            status_code=409,
            detail="目标不存在、状态取值非法或版本已过期（他人已修订），请刷新后重试")
    return goal


@router.post("/goal-plan/goal/{goal_id}/adjudicate")
async def adjudicate_goal(goal_id: str, req: GoalAdjudicateRequest):
    # adjudicated_by 恒为 'user'：本端点只服务前端显式裁决，不信任请求体
    goal = await asyncio.to_thread(
        goal_plan_store.adjudicate_goal,
        goal_id, req.adjudication, req.achieved, "user",
    )
    if goal is None:
        raise HTTPException(status_code=400, detail="裁决取值非法或目标不存在")
    return goal


@router.post("/goal-plan/goal/{goal_id}/continuation/pause")
async def pause_goal_continuation(goal_id: str):
    """用户显式暂停自动推进；不改目标裁决与计划步骤，恢复走 continuation/resume。"""
    paused = await asyncio.to_thread(goal_continuation.pause, goal_id)
    if not paused:
        raise HTTPException(status_code=404, detail="该目标尚未进入自动推进")
    logger.info("[goal_plan] 用户暂停自动推进 goal=%s", goal_id)
    return {"paused": True, "goal_id": goal_id}


@router.post("/goal-plan/goal/{goal_id}/continuation/resume")
async def resume_goal_continuation(goal_id: str):
    """用户处理完阻塞后显式恢复自动推进；重置自动提案窗口并按窗口配额补终身宽限；不改目标裁决。"""
    resumed = await asyncio.to_thread(goal_continuation.resume, goal_id)
    if not resumed:
        raise HTTPException(status_code=404, detail="该目标尚未进入自动推进")
    from agent.replan_service import grant_user_resume_quota
    try:
        await asyncio.to_thread(grant_user_resume_quota, goal_id)
    except Exception as e:
        # 恢复（paused=0）已提交成功；宽限额度写入失败不推翻用户恢复结果，只告警
        logger.warning("[goal_plan] 记录自动重规划恢复宽限失败 goal=%s: %s", goal_id, e)
    _wake_engine()
    return {"resumed": True, "goal_id": goal_id}


@router.post("/goal-plan/plan/{plan_id}/approve")
async def approve_plan(plan_id: str):
    """用户显式批准：awaiting_approval → approved。模型侧没有对应工具入口。"""
    plan = await asyncio.to_thread(goal_plan_store.approve_plan, plan_id)
    if plan is None:
        raise HTTPException(
            status_code=409, detail="计划不存在或不处于等待批准状态（只能批准一次）")
    logger.info("[goal_plan] 用户批准计划 plan=%s", plan_id)
    # 批准前可能经 /steps 编辑过步骤：以最终批准版本为准确认提案 diff（无提案时为空操作）
    from agent.replan_service import refresh_proposal_diff_for_plan
    await asyncio.to_thread(refresh_proposal_diff_for_plan, plan_id)
    await asyncio.to_thread(_activate_approved_goal_plan, plan)
    _wake_engine()
    return plan


@router.post("/goal-plan/plan/{plan_id}/steps")
async def replace_plan_steps(plan_id: str, req: PlanStepsRequest):
    """用户批准前手动编辑步骤（整表替换、按新顺序重排编号）。

    仅 awaiting_approval 且步骤全 pending 可编辑；批准后步骤由模型
    step_transition 经 FSM 推进，不走本端点。保存不改变批准门状态。
    """
    steps, reason = await asyncio.to_thread(
        goal_plan_store.replace_plan_steps, plan_id,
        [{"title": s.title, "detail": s.detail} for s in req.steps])
    if steps is None:
        status_code = 409 if ("待批准" in reason or "开始执行" in reason) else 400
        raise HTTPException(status_code=status_code, detail=reason)
    plan = await asyncio.to_thread(goal_plan_store.get_plan, plan_id)
    # 若该待批计划来自自动修订提案，立即按编辑结果重算 diff 供横幅展示与审计留痕
    from agent.replan_service import refresh_proposal_diff_for_plan
    await asyncio.to_thread(refresh_proposal_diff_for_plan, plan_id)
    logger.info("[goal_plan] 用户编辑计划步骤 plan=%s steps=%d", plan_id, len(steps))
    return {"plan": plan, "steps": steps}


@router.post("/goal-plan/plan/{plan_id}/replan")
async def replan_plan(plan_id: str):
    """用户触发重规划：旧 plan → superseded（evidence 保留），随后由模型
    重新 plan_propose 产出新版本（version 递增），再次经本模块批准。"""
    plan = await asyncio.to_thread(goal_plan_store.get_plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="计划不存在")
    ok = await asyncio.to_thread(goal_plan_store.supersede_plan, plan_id)
    if not ok:
        raise HTTPException(status_code=409, detail="计划不处于活动状态，无法重置")
    steps = await asyncio.to_thread(goal_plan_store.get_steps, plan_id)
    logger.info("[goal_plan] 用户重置计划 plan=%s（%d 步归档）", plan_id, len(steps))
    _wake_engine()
    return {
        "superseded_plan_id": plan_id,
        "archived_steps": [
            {"ordinal": s["ordinal"], "title": s["title"], "status": s["status"],
             "evidence": s["evidence"]}
            for s in steps
        ],
    }


@router.post("/goal-plan/plan/{plan_id}/abandon")
async def abandon_plan(plan_id: str):
    ok = await asyncio.to_thread(goal_plan_store.abandon_plan, plan_id)
    if not ok:
        raise HTTPException(status_code=409, detail="计划不处于活动状态")
    logger.info("[goal_plan] 用户放弃计划 plan=%s", plan_id)
    _wake_engine()
    return {"abandoned": True, "plan_id": plan_id}
