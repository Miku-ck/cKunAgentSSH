"""goal/plan 结构化模型工具 — goal_propose / plan_write / plan_step

统一动态计划（兼作工作记忆，取代旧 todo_write / plan_propose / step_transition）：
- goal_propose：提出目标草案（逻辑不变），裁决仍只能由用户在 REST 侧完成；
- plan_write：新建或滚动修订唯一持久计划，只传未完成步骤（已完成/已跳过自动锁定），
  返回最新完整步骤表与 1 起始序号；需确认门时进入 awaiting_approval 并停轮，否则
  直接落 active 本轮即执行；
- plan_step：按 1 起始序号更新步骤状态，completed 证据由真实工具 activity 自动汇总。

不变量（守卫 test_goal_plan_approval_gate）：
- 模型侧标识符不含批准/裁决类函数入口（AST 扫描），目标 achieved 只能由用户裁决；
  用户显式确认计划的动作只由 routes/goal_plan.py 写入 actor='user'。
"""
import asyncio
import logging

from agent.tools import BaseTool, ToolResult, ToolMeta, ToolContext

logger = logging.getLogger(__name__)

_MAX_STATEMENT_CHARS = 2000
_MAX_CRITERIA = 10
_MAX_CRITERIA_CHARS = 200
_MAX_STEPS = 30
_MAX_STEP_TITLE_CHARS = 120
_MAX_STEP_DETAIL_CHARS = 1000

_STATUS_LABEL = {
    "pending": "待执行", "in_progress": "进行中", "completed": "已完成",
    "blocked": "受阻", "skipped": "已跳过",
}


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text[:limit]


def _meta(context: ToolContext) -> dict:
    m = getattr(context, "metadata", None)
    if not isinstance(m, dict):
        m = {}
        context.metadata = m
    return m


def _format_steps(steps: list[dict]) -> str:
    lines = []
    for s in steps:
        label = _STATUS_LABEL.get(str(s.get("status") or ""), str(s.get("status") or ""))
        line = f"#{s.get('ordinal')} [{label}] {s.get('title')}"
        if s.get("status") == "completed" and s.get("evidence"):
            line += f" — {str(s['evidence'])[:60]}"
        elif s.get("status") == "blocked" and s.get("blocked_reason"):
            line += f" — 受阻：{str(s['blocked_reason'])[:60]}"
        lines.append(line)
    return "\n".join(lines)


class GoalProposeTool(BaseTool):
    """提出目标草案：写明「达成什么、怎么算成功」，经用户裁决后成为执行锚。"""

    name = "goal_propose"
    description = (
        "把『这次任务达成什么、怎么算成功』写成结构化目标草案（goal）。在动手前调用："
        "给出一句目标陈述与可判定的成功标准列表。草案需经用户裁决生效后成为执行锚，"
        "后续每轮执行都会复现注入，完成判定以此为准，不擅自降低标准。"
        "若会话已有目标，本工具会失败 —— 目标修订由用户在前端完成。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "目标短标题（一句话，≤60 字）"},
            "statement": {"type": "string", "description": "目标陈述：达成什么、边界、怎么算成功"},
            "background": {"type": "string", "description": "可选：需求背景 / 约束 / 范围说明（会写入目标的背景字段）"},
            "criteria": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可判定的成功标准列表（每条一句话，建议 1-5 条）",
            },
        },
        "required": ["statement"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=False,
                    idempotent=False)

    async def execute(self, context: ToolContext, statement: str,
                      title: str = "", background: str = "",
                      criteria: list | None = None) -> ToolResult:
        if not context.conversation_id:
            return ToolResult(False, "", "无会话上下文，无法设立目标。请在会话内运行。",
                              priority="high")
        statement = _clip(statement, _MAX_STATEMENT_CHARS)
        if not statement:
            return ToolResult(False, "", "目标陈述不能为空。请先理解需求再提炼成功标准。",
                              priority="high")
        crit_items = [
            {"id": f"c{i}", "text": _clip(str(text), _MAX_CRITERIA_CHARS),
             "met": False, "evidence": ""}
            for i, text in enumerate((criteria or [])[:_MAX_CRITERIA], start=1)
            if str(text or "").strip()
        ]
        from db import goal_plan_store
        goal = await asyncio.to_thread(
            goal_plan_store.create_goal,
            context.conversation_id, _clip(title, 60), statement,
            _clip(background, _MAX_STATEMENT_CHARS), crit_items, "model_propose",
        )
        if goal is None:
            return ToolResult(
                False, "",
                "本会话已存在目标（或写入失败）。目标修订由用户在前端完成，不要重复提出。",
                priority="high",
            )
        n = len(goal.get("criteria") or [])
        return ToolResult(True, (
            "目标草案已提交，等待用户裁决生效。\n"
            f"目标：{statement[:80]}\n成功标准 {n} 条。\n"
            "裁决前请只做只读调研，不要执行变更操作。"
        ))


class PlanWriteTool(BaseTool):
    """新建或滚动修订统一计划（工作记忆）：只需传未完成步骤，返回最新序号表。"""

    name = "plan_write"
    description = (
        "新建或滚动修订当前会话的唯一执行计划（兼作工作记忆，取代待办清单）。"
        "steps 传「未完成步骤」的新列表（每步 title 动宾结构、detail 写做法/验证要点）；"
        "已完成/已跳过的步骤由系统自动锁定保留在原相对位置，不要重复传入。"
        "无需先建目标；普通调整直接生效不打断执行，系统会返回按 1 编号、重排后的完整步骤表，"
        "后续用 plan_step(step_no=序号) 推进。若当前处于需用户确认的规划/待确认阶段或用户"
        "显式要求先出计划，本工具会把计划置为待确认并暂停本轮；执行中的计划若发生大改"
        "（主机范围扩大或大量替换剩余步骤）也会退回待确认由用户拍板。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "可选：计划简短说明（不单独建字段）"},
            "reason": {"type": "string", "description": "可选：本次新建/调整计划的原因（大改时请说明）"},
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "步骤名（一句话，≤120 字）"},
                        "detail": {"type": "string", "description": "可选：做法 / 交付物 / 验证判据"},
                    },
                    "required": ["title"],
                    "additionalProperties": False,
                },
                "description": "未完成步骤的有序列表（1~30 步，不含已完成/已跳过步骤）",
            },
        },
        "required": ["steps"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=False,
                    idempotent=False)

    async def execute(self, context: ToolContext, steps: list | None = None,
                      reason: str = "", title: str = "") -> ToolResult:
        if not context.conversation_id:
            return ToolResult(False, "", "无会话上下文，无法写计划。请在会话内运行。",
                              priority="high")
        items = []
        for step in (steps or [])[:_MAX_STEPS + 5]:
            item = step if isinstance(step, dict) else {}
            t = _clip(str(item.get("title") or ""), _MAX_STEP_TITLE_CHARS)
            if t:
                items.append({
                    "title": t,
                    "detail": _clip(str(item.get("detail") or ""), _MAX_STEP_DETAIL_CHARS),
                })
        if not items:
            return ToolResult(False, "", "计划步骤不能为空：请给出至少一个有明确交付物的步骤。",
                              priority="high")

        from agent.plan_progress import is_major_change
        from db import goal_plan_store

        meta = _meta(context)
        cid = context.conversation_id
        existing = await asyncio.to_thread(goal_plan_store.get_active_plan, cid)
        old_steps = (
            await asyncio.to_thread(goal_plan_store.get_steps, existing["plan_id"])
            if existing else []
        )
        goal = await asyncio.to_thread(goal_plan_store.get_goal_by_conversation, cid)

        major_reason = ""
        to_status = "active"
        gate = False
        if existing and existing.get("status") == "awaiting_approval":
            to_status = "awaiting_approval"
        elif existing and existing.get("status") in ("active", "approved"):
            major, major_reason = is_major_change(
                old_steps, items,
                goal_text=str((goal or {}).get("statement") or ""),
                target_host=str(meta.get("target_host") or ""),
            )
            if major:
                to_status = "awaiting_approval"
                gate = True
        else:
            requires_gate = bool(
                meta.get("plan_requires_confirmation")
                or (meta.get("plan_intent") and not meta.get("plan_draft_provided"))
            )
            if requires_gate:
                to_status = "awaiting_approval"
                gate = True

        plan, merged_steps, action = await asyncio.to_thread(
            goal_plan_store.apply_plan_write,
            cid, str((goal or {}).get("goal_id") or (existing or {}).get("goal_id") or ""),
            items, to_status,
        )
        if plan is None:
            return ToolResult(False, "", "计划保存失败：步骤为空或数量超限（1~30 步）。",
                              priority="high")

        meta["_plan_touched_in_run"] = True
        meta["_plan_dirty"] = True
        meta["_gp_plan_id"] = plan["plan_id"]
        meta["_gp_plan_version"] = int(plan.get("version") or 0)

        verb = "已创建" if action == "created" else "已滚动更新"
        table = _format_steps(merged_steps)
        if plan.get("status") == "awaiting_approval":
            meta["plan_active_turn"] = False
            meta["permission_mode"] = "plan"
            if gate:
                meta["_plan_gate_stop"] = True
                meta["_plan_gate_major_reason"] = major_reason
            cause = f"（触发原因：{major_reason}）" if major_reason else ""
            if gate:
                tail = "当前处于待用户确认状态：确认前请只做只读调研，本轮将停止等待用户在计划卡确认执行。"
            else:
                tail = (
                    "当前仍为待用户确认草稿（确认前只做只读操作，不做变更）。"
                    "请向用户简要说明本次步骤改动，并提醒用户在上方计划卡点击「确认并执行」后继续。"
                )
            return ToolResult(True, (
                f"计划{verb} v{plan.get('version')}，共 {len(merged_steps)} 步{cause}。"
                f"{tail}\n{table}"
            ))

        meta["plan_active_turn"] = True
        meta["plan_requires_confirmation"] = False
        current = next(
            (s for s in merged_steps if s.get("status") == "in_progress"),
            next((s for s in merged_steps if s.get("status") == "pending"), None),
        )
        meta["_current_step_no"] = int(current["ordinal"]) if current else 0
        meta["_plan_current_step_title"] = str(current["title"]) if current else ""
        return ToolResult(True, (
            f"计划{verb} v{plan.get('version')}（{len(merged_steps)} 步），已直接生效并继续执行。"
            "请按下面序号推进：每步开始/完成/受阻用 plan_step(step_no=序号, to_status=...) 更新；"
            "后续修订继续用 plan_write（只传未完成步骤）。\n"
            f"{table}"
        ))


class PlanStepTool(BaseTool):
    """按 1 起始序号推进步骤状态：证据自动汇总，完成一步自动衔接下一步。"""

    name = "plan_step"
    description = (
        "更新当前会话活动计划中某一步的状态（step_no 为计划表中的 1 起始序号，无需 UUID）。"
        "to_status 取值：in_progress（开始/重做某步）、completed（完成；证据由系统自动汇总"
        "本步已执行的工具记录，note 可补一句结论，0 次工具观测也可完成）、blocked（受阻，"
        "必须填 note 说明原因）、skipped（跳过）。completed/skipped 后若仍有后续 pending 步骤，"
        "系统会自动把下一 pending 步置为 in_progress 并在返回中告知；全部步骤终结时计划自动收口为 completed。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "step_no": {"type": "integer", "minimum": 1, "description": "步骤序号（1 起始，见计划步骤表）"},
            "to_status": {
                "type": "string",
                "enum": ["in_progress", "completed", "blocked", "skipped"],
                "description": "目标状态",
            },
            "note": {"type": "string", "description": "可选备注；blocked 时必填受阻原因，completed 时可补结果说明"},
        },
        "required": ["step_no", "to_status"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=False, cacheable=False,
                    idempotent=False)

    async def execute(self, context: ToolContext, step_no: int,
                      to_status: str, note: str = "") -> ToolResult:
        if not context.conversation_id:
            return ToolResult(False, "", "无会话上下文。", priority="high")
        if isinstance(step_no, bool) or not isinstance(step_no, int) or step_no < 1:
            return ToolResult(False, "", "step_no 必须是 ≥1 的整数序号。", priority="high")
        if to_status not in ("in_progress", "completed", "blocked", "skipped"):
            return ToolResult(False, "", f"非法目标状态 {to_status!r}。", priority="high")
        if to_status == "blocked" and not (note or "").strip():
            return ToolResult(False, "", "转 blocked 必须在 note 中填写受阻原因。", priority="high")

        from agent.plan_progress import build_step_evidence, flush_obs_buffer
        from db import goal_plan_store

        meta = _meta(context)
        cid = context.conversation_id
        plan = await asyncio.to_thread(goal_plan_store.get_active_plan, cid)
        if plan is None:
            return ToolResult(False, "", "当前会话没有活动计划，请先用 plan_write 建立计划。",
                              priority="high")
        plan_id = plan["plan_id"]
        if plan.get("status") == "active":
            await asyncio.to_thread(flush_obs_buffer, meta, plan_id, context.agent_run_id)
            steps_now = await asyncio.to_thread(goal_plan_store.get_steps, plan_id)
            target = next((s for s in steps_now if int(s["ordinal"]) == int(step_no)), None)
            if target is None:
                return ToolResult(
                    False, "",
                    f"没有第 {step_no} 步（当前共 {len(steps_now)} 步）。\n" + _format_steps(steps_now),
                    priority="high",
                )
            evidence = build_step_evidence(target, note) if to_status == "completed" else ""
        else:
            evidence = (note or "").strip()

        step, next_step, plan_completed, reason = await asyncio.to_thread(
            goal_plan_store.advance_step,
            plan_id, int(step_no), to_status, evidence, note,
            context.agent_run_id, 0,
        )
        if step is None:
            steps_now = await asyncio.to_thread(goal_plan_store.get_steps, plan_id)
            return ToolResult(
                False, "",
                f"状态更新被拒绝：{reason}\n" + _format_steps(steps_now),
                priority="high",
            )

        meta["_plan_touched_in_run"] = True
        meta["_plan_dirty"] = True
        meta["_gp_plan_id"] = plan_id
        if plan_completed:
            meta["plan_completed_in_run"] = True
            meta["_current_step_no"] = 0
            meta["_plan_current_step_title"] = ""
        else:
            cur_no = int(next_step["ordinal"]) if next_step else (
                int(step["ordinal"]) if step["status"] == "in_progress" else 0
            )
            meta["_current_step_no"] = cur_no
            nxt = next_step or (step if step["status"] == "in_progress" else None)
            meta["_plan_current_step_title"] = str(nxt["title"]) if nxt else ""

        steps_all = await asyncio.to_thread(goal_plan_store.get_steps, plan_id)
        table = _format_steps(steps_all)
        label = _STATUS_LABEL.get(to_status, to_status)
        if plan_completed:
            msg = (
                f"第 {step_no} 步「{step['title']}」已标记为{label}。全部步骤已终结，"
                "计划已自动收口为 completed（Goal 达成与否仍由用户裁决，不受影响）。"
                "请向用户总结执行结果。"
            )
        elif next_step:
            msg = (
                f"第 {step_no} 步「{step['title']}」已标记为{label}；"
                f"已自动推进到第 {next_step['ordinal']} 步「{next_step['title']}」（in_progress）。"
            )
        else:
            msg = f"第 {step_no} 步「{step['title']}」已标记为{label}。"
        return ToolResult(True, f"{msg}\n最新步骤表：\n{table}")
