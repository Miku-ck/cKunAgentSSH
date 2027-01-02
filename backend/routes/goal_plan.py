"""goal/plan 结构化 REST — 用户侧入口（读 + Goal 裁决 / Plan 确认执行、保存草稿、放弃）。

与模型侧的分工（口径单一）：
- 模型侧工具 goal_propose / plan_write / plan_step 维护计划与步骤推进；
- 本模块服务前端显式动作：Plan 确认执行置 active 且 approved_by='user'（服务端硬置），
  确认后由前端在当前对话自动发起前台 run 执行，不存在后台自动推进；
- Goal 的创建 / 修订 / 裁决端点保持原有契约不变；
- 读取失败降级为空快照，绝不抛。
"""
import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from db import goal_plan_store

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


class PlanApproveRequest(BaseModel):
    steps: Optional[list[PlanStepInput]] = Field(default=None, min_length=1, max_length=30)


def _criteria_payload(raw: Optional[list[str]]) -> list[dict]:
    return [
        {"id": f"c{i}", "text": (text or "").strip()[:200],
         "met": False, "evidence": ""}
        for i, text in enumerate(raw or [], start=1)
        if (text or "").strip()
    ]


@router.get("/goal-plan/state")
async def get_goal_plan_state(conversation_id: str = ""):
    """会话级快照：goal + 活动 plan + steps（含 activity）+ progress。"""
    return await asyncio.to_thread(goal_plan_store.get_snapshot, conversation_id or "")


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


@router.post("/goal-plan/plan/{plan_id}/approve")
async def approve_plan(plan_id: str, req: Optional[PlanApproveRequest] = None):
    """用户确认并执行：原子保存步骤（若携带）+ 置 active + approved_by='user'。"""
    steps_payload = (
        [{"title": s.title, "detail": s.detail} for s in req.steps]
        if req is not None and req.steps is not None else None
    )
    plan = await asyncio.to_thread(goal_plan_store.approve_plan, plan_id, steps_payload)
    if plan is None:
        raise HTTPException(
            status_code=409, detail="计划不存在、不在待确认状态（只能确认一次）或步骤为空")
    logger.info("[goal_plan] 用户确认执行计划 plan=%s", plan_id)
    return plan


@router.post("/goal-plan/plan/{plan_id}/steps")
async def replace_plan_steps(plan_id: str, req: PlanStepsRequest):
    """保存待确认草稿步骤（仅 awaiting_approval 且全 pending，不改变确认状态）。"""
    steps, reason = await asyncio.to_thread(
        goal_plan_store.replace_plan_steps, plan_id,
        [{"title": s.title, "detail": s.detail} for s in req.steps])
    if steps is None:
        status_code = 409 if ("待批准" in reason or "待确认" in reason or "开始执行" in reason) else 400
        raise HTTPException(status_code=status_code, detail=reason)
    plan = await asyncio.to_thread(goal_plan_store.get_plan, plan_id)
    logger.info("[goal_plan] 用户保存草稿步骤 plan=%s steps=%d", plan_id, len(steps))
    return {"plan": plan, "steps": steps}


@router.post("/goal-plan/plan/{plan_id}/abandon")
async def abandon_plan(plan_id: str):
    ok = await asyncio.to_thread(goal_plan_store.abandon_plan, plan_id)
    if not ok:
        raise HTTPException(status_code=409, detail="计划不处于活动状态")
    logger.info("[goal_plan] 用户放弃计划 plan=%s", plan_id)
    return {"abandoned": True, "plan_id": plan_id}
