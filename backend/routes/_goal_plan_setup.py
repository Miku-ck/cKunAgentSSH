"""goal/plan run 前装配 — 提示词注入段、permission_mode 推导、metadata 填充。

单一出口 load_goal_plan_state：
- injection：goal（陈述 + criteria，原口径保留）→ 活动 plan 步骤（带 1 起始序号、
  状态与证据/受阻说明，不带 UUID）→ 简短工作方式提示；
- force_plan：存在 awaiting_approval plan 时为 True —— 服务端强制本次 run 只读
  （PlanModeGuard 硬拦截写工具/写命令，plan_write/plan_step 在白名单内可用）；
- metadata：per-run 指针缓存（_gp_*）与 completion guard 兼容键
  （_goal_text / _goal_self_checked，见 test_completion_guard）。

任何读取失败一律降级（injection="" / force_plan=False），绝不让它拖垮 run。
"""
from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

_PLAN_STATUS_FORCE_PLAN = ("awaiting_approval",)


def load_goal_plan_state(conversation_id: str) -> dict[str, Any]:
    """读会话结构化 goal/plan 并装配 run 前状态。绝不抛（降级为空态）。"""
    empty: dict[str, Any] = {
        "injection": "",
        "force_plan": False,
        "goal_id": "",
        "plan_id": "",
        "plan_version": 0,
        "active_step_id": "",
        "goal_statement": "",
        "criteria_json": "[]",
        "is_conversation_only": False,
        "plan_active": False,
    }
    if not conversation_id:
        return empty
    try:
        from db import goal_plan_store

        snap = goal_plan_store.get_snapshot(conversation_id)
    except Exception as e:  # 存储故障：注入与只读强制同时降级，run 照常
        logger.warning("[goal_plan] run 装配读取失败（降级为空）cid=%s: %s",
                       conversation_id, e)
        return empty

    goal = snap.get("goal")
    plan = snap.get("plan")
    steps: list[dict[str, Any]] = snap.get("steps") or []
    progress = snap.get("progress") or {}
    state = dict(empty)

    if goal is None and plan is None:
        return state

    lines: list[str] = []
    # 目标陈述/criteria/步骤标题/证据/受阻说明都是模型可写或由工具活动汇总来的动态文本，
    # 会拼进 system prompt 的 [目标]/[计划] 段：逐字段清洗（压平换行 + 中和行首伪段头），
    # 否则可借步骤标题里的 "\n[系统拦截] …" 伪造受信任段头。纯文本清洗对正常内容无变化。
    from agent.prompt_safety import sanitize_prompt_field

    if goal is not None:
        state["goal_id"] = goal["goal_id"]
        state["goal_statement"] = goal["statement"]
        criteria = goal.get("criteria") or []
        state["criteria_json"] = json.dumps(criteria, ensure_ascii=False)
        lines.append("[目标]")
        lines.append("本次任务的成功标准（执行中以此为准）：")
        lines.append(sanitize_prompt_field(goal["statement"]))
        if criteria:
            lines.append("逐条标准（x 为用户已确认达成）：")
            for item in criteria:
                mark = "x" if bool(item.get("met")) else " "
                text = sanitize_prompt_field(item.get("text") or "")
                if text:
                    lines.append(f"- [{mark}] {text}")

    active_step_id = ""
    if plan is not None:
        state["plan_id"] = plan["plan_id"]
        state["plan_version"] = plan["version"]
        state["force_plan"] = plan["status"] in _PLAN_STATUS_FORCE_PLAN
        state["plan_active"] = plan["status"] in ("active", "approved")
        status_label = {
            "awaiting_approval": "待用户确认（确认前只能只读调研）",
            "active": "执行中（本轮可按计划推进）",
            "completed": "已全部完成",
        }.get(plan["status"], plan["status"])
        lines.append("[计划]")
        lines.append(
            f"当前计划 v{plan['version']}（{status_label}），共"
            f" {progress.get('total', len(steps))} 步、已完成"
            f" {progress.get('completed', 0)} 步。"
        )
        for step in steps:
            mark = {"pending": " ", "in_progress": "▶", "completed": "✓",
                    "blocked": "!", "skipped": "-"}.get(step["status"], " ")
            title = sanitize_prompt_field(step["title"])
            line = f"- [{mark}] #{step['ordinal']} {title}"
            detail = sanitize_prompt_field(step.get("detail") or "")
            if detail:
                line += f"（{detail[:80]}）"
            if step["status"] == "completed" and step["evidence"]:
                line += f" — 结果：{sanitize_prompt_field(step['evidence'])[:80]}"
            if step["status"] == "blocked" and step["blocked_reason"]:
                line += f" — 受阻：{sanitize_prompt_field(step['blocked_reason'])[:80]}"
            lines.append(line)
            if step["status"] == "in_progress":
                active_step_id = step["step_id"]
        if plan["status"] == "awaiting_approval":
            lines.append(
                "注意：计划尚未经用户确认，任何写操作都会被系统拒绝。"
                "请只读答疑或调研；用户要求改步骤时用 plan_write（只传未完成步骤）更新这份草稿，"
                "等用户在计划卡点击「确认并执行」。"
            )
        elif plan["status"] == "completed":
            lines.append("该计划步骤已全部完成。若用户提出新的多步任务，用 plan_write 另建新计划。")
        else:
            lines.append(
                "推进方式：用 plan_step(step_no=序号, to_status=...) 更新步骤状态"
                "（completed 证据自动汇总本步工具活动，完成后自动衔接下一 pending 步）；"
                "需调整剩余步骤用 plan_write（只传未完成步骤，已完成步骤自动保留）。"
            )

    if lines:
        if goal is not None:
            lines.append("[工作流]")
            lines.append(
                "尚未产出明确成功标准前，不要擅自宣布任务完成。"
                "目标是否达成由用户裁决，你的自检结论只是建议。"
            )
        state["injection"] = "\n".join(lines)
    state["active_step_id"] = active_step_id
    return state


def fill_run_metadata(metadata: dict[str, Any], state: dict[str, Any]) -> None:
    """把 run 装配结果写入 ctx.metadata（轻量指针缓存，真值恒在 SQLite）。

    _goal_text / _goal_self_checked 是 completion guard 的兼容键（有 goal 的
    run 不重复裁决），语义见 test_completion_guard —— 键名与写入时机不可改。
    """
    metadata["_gp_goal_id"] = state.get("goal_id") or ""
    metadata["_gp_plan_id"] = state.get("plan_id") or ""
    metadata["_gp_plan_version"] = int(state.get("plan_version") or 0)
    metadata["_gp_active_step_id"] = state.get("active_step_id") or ""
    metadata["_gp_criteria_json"] = state.get("criteria_json") or "[]"
    metadata["_goal_text"] = state.get("goal_statement") or ""
    metadata["_goal_self_checked"] = False
    if state.get("plan_active") and state.get("plan_id"):
        from agent.plan_progress import prime_current_step
        prime_current_step(metadata, str(state.get("plan_id") or ""))
