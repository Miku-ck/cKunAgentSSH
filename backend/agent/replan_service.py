"""目标受阻自动重规划服务（Plan-Execute-Replan 的 Replan 提案层）。

安全铁律：
- 本服务只生成 status='awaiting_approval' 的新计划草案，**绝不调用批准逻辑**；
  批准只走 routes/goal_plan.py（approved_by 恒 'user'）。
- 计划模型侧入口（goal_plan_tools.py）不含任何重规划函数 —— 本模块仅供
  GoalContinuationEngine 内部异步调用，不注册进 ToolRegistry。
- 主机范围只收紧不扩大：候选步骤出现原计划未涉及的目标主机即拒绝提案。
"""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
import time
from typing import Any

from agent.harness.llm_client import StreamLLMClient
from db import goal_plan_store, goal_replan_store

logger = logging.getLogger(__name__)

MAX_AUTO_REPLANS = 3          # 默认滑动窗口内最多自动提案次数（与 config 默认值一致）
DEFAULT_WINDOW_S = 1800       # 默认滑动窗口 30 分钟
MIN_WINDOW_S = 60             # 窗口下限，防配置过小导致提案频率失控
DEFAULT_MAX_PER_GOAL = 12     # 单 goal 终身硬顶默认值（手动恢复可累加 bonus 突破）
LLM_TIMEOUT_S = 60.0
MAX_CANDIDATE_STEPS = 12
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HOST_KV_RE = re.compile(r"(?:\bhost\s*[:=]\s*|主机\s*[:：]\s*)([A-Za-z0-9._-]{1,64})", re.I)

_SYSTEM_PROMPT = (
    "你是运维计划修订助手。给定受阻的目标计划与已完成证据，输出修订后的剩余执行步骤。\n"
    "只输出严格 JSON：{\"steps\":[{\"title\":\"步骤标题\",\"detail\":\"具体做法与验收方式\",\"target_host\":\"目标主机或空串\"}]}，"
    "不要 Markdown 代码围栏。\n"
    "规则：1) 步骤数 1~12 步，聚焦未完成与受阻部分，已有完成证据的工作不要重做；"
    "2) 不得扩大目标主机范围（只允许在原计划涉及的主机上操作）；"
    "3) 不得把删除数据、清空配置等不可逆破坏作为默认动作，危险动作须先备份或只读验证；"
    "4) 每步 title 简明动宾结构，detail 写清验证判据。"
)


def extract_hosts(text: str) -> set[str]:
    """提取显式主机标识（IPv4 / host= / 主机:），避免把普通英文单词误判成主机名。"""
    if not text:
        return set()
    hosts = {ip for ip in _IP_RE.findall(text)
             if all(0 <= int(seg) <= 255 for seg in ip.split("."))}
    hosts.update(m.group(1) for m in _HOST_KV_RE.finditer(text))
    return hosts


def _step_text(step: dict[str, Any]) -> str:
    return f"{step.get('title') or ''} {step.get('detail') or ''} {step.get('target_host') or ''}"


def diff_plans(
    old_steps: list[dict[str, Any]],
    new_steps: list[dict[str, Any]],
    allowed_hosts: set[str] | None = None,
) -> dict[str, Any]:
    """纯函数：对比新旧步骤序列差异与主机范围变化，供前端 diff 横幅展示。"""
    old_titles = [str(s.get("title") or "") for s in old_steps]
    new_titles = [str(s.get("title") or "") for s in new_steps]
    added: list[str] = []
    removed: list[str] = []
    modified: list[dict[str, str]] = []
    sm = difflib.SequenceMatcher(a=old_titles, b=new_titles, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete":
            removed.extend(old_titles[i1:i2])
        elif tag == "insert":
            added.extend(new_titles[j1:j2])
        elif tag == "replace":
            old_seg, new_seg = old_titles[i1:i2], new_titles[j1:j2]
            pair_n = min(len(old_seg), len(new_seg))
            for k in range(pair_n):
                modified.append({"old": old_seg[k], "new": new_seg[k]})
            removed.extend(old_seg[pair_n:])
            added.extend(new_seg[pair_n:])
    old_hosts = set().union(*(extract_hosts(_step_text(s)) for s in old_steps)) if old_steps else set()
    new_hosts = set().union(*(extract_hosts(_step_text(s)) for s in new_steps)) if new_steps else set()
    baseline = old_hosts if old_hosts else (set(allowed_hosts or ()) if allowed_hosts else None)
    unexpected = sorted(new_hosts - baseline) if baseline is not None else []
    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "old_hosts": sorted(old_hosts),
        "new_hosts": sorted(new_hosts),
        "host_scope_expanded": bool(unexpected),
        "unexpected_hosts": unexpected,
    }


def _parse_candidate_steps(content: str) -> list[dict[str, Any]] | None:
    """从模型输出提取 JSON 步骤列表并做字段白名单清洗；不合法返回 None。"""
    text = (content or "").strip()
    if not text:
        return None
    start_candidates = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not start_candidates:
        return None
    decoder = json.JSONDecoder()
    try:
        data, _ = decoder.raw_decode(text[min(start_candidates):])
    except ValueError:
        return None
    raw_steps = data.get("steps") if isinstance(data, dict) else data
    if not isinstance(raw_steps, list) or not (1 <= len(raw_steps) <= MAX_CANDIDATE_STEPS):
        return None
    steps: list[dict[str, Any]] = []
    for item in raw_steps:
        if not isinstance(item, dict):
            return None
        title = str(item.get("title") or "").strip()[:120]
        if not title:
            return None
        detail = str(item.get("detail") or "").strip()[:800]
        target_host = str(item.get("target_host") or "").strip()[:120]
        steps.append({"title": title, "detail": detail, "target_host": target_host})
    return steps


def resolve_replan_budgets() -> dict[str, int]:
    """从全局 settings 读取预算三元组并做边界钳制；非法值回落默认并告警。

    动态读 settings 属性（而非 import 期固化为常量），便于运行时 monkeypatch 与测试覆盖。
    """
    from config import settings
    try:
        w = int(getattr(settings, "agent_auto_replan_max_per_window", MAX_AUTO_REPLANS))
    except (TypeError, ValueError):
        w = MAX_AUTO_REPLANS
        logger.warning("[replan] max_per_window 非整数，回落默认 %d", MAX_AUTO_REPLANS)
    try:
        ws = int(getattr(settings, "agent_auto_replan_window_s", DEFAULT_WINDOW_S))
    except (TypeError, ValueError):
        ws = DEFAULT_WINDOW_S
        logger.warning("[replan] window_s 非整数，回落默认 %d", DEFAULT_WINDOW_S)
    try:
        g = int(getattr(settings, "agent_auto_replan_max_per_goal", DEFAULT_MAX_PER_GOAL))
    except (TypeError, ValueError):
        g = DEFAULT_MAX_PER_GOAL
        logger.warning("[replan] max_per_goal 非整数，回落默认 %d", DEFAULT_MAX_PER_GOAL)

    if w < 0:
        logger.warning("[replan] max_per_window=%d 非法（负数），回落默认 %d", w, MAX_AUTO_REPLANS)
        w = MAX_AUTO_REPLANS
    if ws <= 0:
        logger.warning("[replan] window_s=%d 非法，回落默认 %d", ws, DEFAULT_WINDOW_S)
        ws = DEFAULT_WINDOW_S
    elif ws < MIN_WINDOW_S:
        logger.warning("[replan] window_s=%d 小于下限 %d，钳制为 %d", ws, MIN_WINDOW_S, MIN_WINDOW_S)
        ws = MIN_WINDOW_S
    if g <= 0:
        logger.warning("[replan] max_per_goal=%d 非法，回落默认 %d", g, DEFAULT_MAX_PER_GOAL)
        g = DEFAULT_MAX_PER_GOAL
    if g < w:
        logger.warning("[replan] max_per_goal=%d 小于 max_per_window=%d，终身硬顶将先于窗口配额触发", g, w)
    return {"max_per_window": w, "window_s": ws, "max_per_goal": g}


def budget_status(
    goal_id: str, budgets: dict[str, int] | None = None, *, now_ts: int | None = None,
) -> dict[str, Any]:
    """计算双阈值预算占用与阻断原因（"" / "replan_cooldown" / "replan_budget"）。

    - 窗口维度：从 max(now - window_s, granted_at) 起算提案数；granted_at 更晚时严格大于比较，
      避免手动恢复当秒的旧提案占用新窗口名额。
    - 终身维度：历史总提案数 >= max_per_goal + 人工累加 bonus 时硬阻断（reason=replan_budget）。
    - max_per_window == 0 表示用户显式设「只暂停等人、不自动提案」，恒返回 replan_budget。
    """
    b = dict(budgets) if budgets is not None else resolve_replan_budgets()
    now_i = int(time.time()) if now_ts is None else int(now_ts)
    grant = goal_replan_store.get_grant(goal_id) or {}
    granted_at = int(grant.get("granted_at") or 0)
    bonus = int(grant.get("bonus") or 0)
    used_total = goal_replan_store.count_auto_proposals(goal_id)
    total_limit = int(b["max_per_goal"]) + bonus
    window_limit = int(b["max_per_window"])

    window_start = now_i - int(b["window_s"])
    if granted_at > window_start:
        used_window = goal_replan_store.count_since(goal_id, granted_at, exclusive_after=True)
    else:
        used_window = goal_replan_store.count_since(goal_id, window_start)

    block_reason = ""
    if window_limit <= 0 or used_total >= total_limit:
        block_reason = "replan_budget"
    elif used_window >= window_limit:
        block_reason = "replan_cooldown"
    return {
        "block_reason": block_reason,
        "used_window": used_window, "window_limit": window_limit,
        "used_total": used_total, "total_limit": total_limit,
        "granted_at": granted_at, "window_s": int(b["window_s"]),
    }


def replan_budget_exhausted(goal_id: str, budgets: dict[str, int] | None = None) -> bool:
    """是否已达自动提案预算上限（窗口配额或终身硬顶，含人工宽限）。"""
    if budgets is None:
        return bool(budget_status(goal_id)["block_reason"])
    return bool(budget_status(goal_id, budgets)["block_reason"])


def replan_block_reason(goal_id: str) -> str:
    """预算耗尽时区分是冷却窗口（replan_cooldown）还是硬预算（replan_budget）。"""
    try:
        return str(budget_status(goal_id)["block_reason"] or "replan_budget")
    except Exception as e:
        logger.debug("[replan] 读取预算阻断原因失败，按 replan_budget 处理: %s", e)
        return "replan_budget"


def grant_user_resume_quota(
    goal_id: str, budgets: dict[str, int] | None = None,
) -> dict[str, Any]:
    """用户显式「恢复推进」时：重置窗口起点，并按窗口配额给终身硬顶累加 bonus。

    不删除任何历史提案审计行；max_per_window=0 时仍不自动提案（预算显式关闭优先）。
    """
    b = dict(budgets) if budgets is not None else resolve_replan_budgets()
    inc = max(1, int(b["max_per_window"])) if int(b["max_per_window"]) > 0 else 0
    return goal_replan_store.record_grant(goal_id, bonus_increment=inc, reset_window=True)


def refresh_proposal_diff_for_plan(plan_id: str) -> dict[str, Any] | None:
    """计划步骤被用户编辑或批准时重算提案 diff 并写回审计行；无对应提案返回 None。

    基线恒为被取代的旧计划步骤，新版本取当前计划实际步骤（含用户编辑结果）。
    编辑后主机范围越界只告警不阻断（编辑权在用户），仍如实写入 host_scope_expanded。
    """
    if not plan_id:
        return None
    try:
        proposal = goal_replan_store.get_by_new_plan(plan_id)
        if proposal is None:
            return None
        old_steps = goal_plan_store.get_steps(str(proposal.get("old_plan_id") or ""))
        new_steps = goal_plan_store.get_steps(plan_id)
        diff = diff_plans(old_steps, new_steps)
        if diff["host_scope_expanded"]:
            logger.warning("[replan] 用户编辑后的计划主机范围超出原计划 %s proposal=%s",
                           diff["unexpected_hosts"], proposal.get("id"))
        goal_replan_store.update_diff(str(proposal["id"]), diff)
        return diff
    except Exception as e:  # 重算是展示/审计增强，失败不得阻断编辑保存或批准
        logger.warning("[replan] 重算提案 diff 失败 plan=%s: %s", plan_id, e)
        return None


def latest_proposal_for_frontend(conversation_id: str) -> dict[str, Any] | None:
    try:
        return goal_replan_store.latest_for_conversation(conversation_id)
    except Exception as e:  # 快照读取是增强展示，提案表故障不得拖垮 /goal-plan/state
        logger.debug("[replan] 读取最新提案失败（忽略）: %s", e)
        return None


def _build_user_prompt(goal: dict[str, Any], old_steps: list[dict[str, Any]], trigger_reason: str) -> str:
    old_lines = []
    for s in old_steps:
        line = f"- #{s.get('ordinal')} [{s.get('status')}] {s.get('title')}：{s.get('detail') or ''}"
        if s.get("blocked_reason"):
            line += f" | 受阻原因：{s['blocked_reason']}"
        if s.get("evidence"):
            line += f" | 证据：{str(s['evidence'])[:300]}"
        old_lines.append(line)
    criteria = [str(c.get("text") or "") for c in (goal.get("criteria") or []) if isinstance(c, dict)]
    return (
        f"[目标] {goal.get('title') or ''}\n{goal.get('statement') or ''}\n"
        f"[上下文] {goal.get('context') or ''}\n"
        f"[验收标准] {json.dumps(criteria, ensure_ascii=False)}\n"
        f"[触发重规划原因] {trigger_reason}\n"
        f"[原计划步骤]\n" + "\n".join(old_lines) + "\n\n请输出修订后的剩余步骤 JSON。"
    )


async def propose_replan(
    conversation_id: str,
    goal_id: str,
    old_plan_id: str,
    trigger_reason: str,
    *,
    allowed_hosts: set[str] | None = None,
    model_cfg: dict[str, Any] | None = None,
    llm_client: Any = None,
    budgets: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    """生成新修订计划提案（awaiting_approval）。返回提案记录；跳过/失败返回 None。"""
    from agent.headless_run import resolve_model

    exhausted = (replan_budget_exhausted(goal_id) if budgets is None
                 else replan_budget_exhausted(goal_id, budgets))
    if exhausted:
        logger.info("[replan] 目标 %s 已达自动重规划预算上限，不再提案", goal_id)
        return None
    goal = await asyncio.to_thread(goal_plan_store.get_goal_by_conversation, conversation_id)
    old_plan = await asyncio.to_thread(goal_plan_store.get_plan, old_plan_id)
    active = await asyncio.to_thread(goal_plan_store.get_active_plan, conversation_id)
    if (not goal or goal.get("goal_id") != goal_id or goal.get("status") != "active"
            or not old_plan or old_plan.get("status") not in ("approved", "active")
            or not active or active.get("plan_id") != old_plan_id):
        return None
    old_steps = await asyncio.to_thread(goal_plan_store.get_steps, old_plan_id)
    base_hosts = set(allowed_hosts or ())
    base_hosts |= extract_hosts(" ".join(str(goal.get(k) or "") for k in ("title", "statement", "context")))
    for s in old_steps:
        base_hosts |= extract_hosts(_step_text(s))

    cfg = model_cfg if model_cfg is not None else await asyncio.to_thread(resolve_model)
    if not cfg:
        logger.warning("[replan] 未配置默认模型，跳过重规划提案 goal=%s", goal_id)
        return None
    model_name = str(cfg.get("model_id") or cfg.get("id") or "")
    client = llm_client or StreamLLMClient(
        base_url=str(cfg.get("base_url") or ""),
        api_key=str(cfg.get("api_key") or ""),
    )
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _build_user_prompt(goal, old_steps, trigger_reason)},
    ]
    try:
        out = await asyncio.wait_for(
            client.call(
                messages=messages, tools=[], model=model_name, temperature=0.2,
                max_tokens=4096, enable_thinking=False,
            ),
            timeout=LLM_TIMEOUT_S,
        )
    except Exception as e:  # 含 TimeoutError：提案失败不阻断暂停态，由用户接管
        logger.warning("[replan] 重规划 LLM 调用失败 goal=%s: %s", goal_id, e)
        return None

    candidate = _parse_candidate_steps(getattr(out, "content", "") or "")
    if not candidate:
        logger.warning("[replan] 模型输出非合法步骤 JSON，丢弃提案 goal=%s", goal_id)
        return None
    diff = diff_plans(old_steps, candidate, base_hosts)
    if diff["host_scope_expanded"]:
        logger.warning("[replan] 候选计划主机范围越界 %s，拒绝提案 goal=%s",
                       diff["unexpected_hosts"], goal_id)
        return None

    # 二次复核：LLM 调用期间用户可能已手动重置/换计划，绝不覆盖用户决策
    current = await asyncio.to_thread(goal_plan_store.get_active_plan, conversation_id)
    if not current or current.get("plan_id") != old_plan_id:
        return None
    if not await asyncio.to_thread(goal_plan_store.supersede_plan, old_plan_id):
        return None
    new_plan = await asyncio.to_thread(
        goal_plan_store.create_plan_with_steps,
        conversation_id, goal_id, candidate,
        old_plan_id, "awaiting_approval",
    )
    if not new_plan:
        logger.warning("[replan] 旧计划已归档但新计划创建失败（存在并发计划）cid=%s", conversation_id)
        return None
    seq = goal_replan_store.count_auto_proposals(goal_id) + 1
    proposal = await asyncio.to_thread(
        goal_replan_store.create_proposal,
        goal_id=goal_id, conversation_id=conversation_id,
        old_plan_id=old_plan_id, new_plan_id=str(new_plan["plan_id"]),
        reason=trigger_reason, diff=diff, replan_seq=seq,
    )
    if proposal is None:
        # 新计划已落库待批，即便审计行并发冲突也照常返回合成信息供调用方判断成功
        return {"goal_id": goal_id, "old_plan_id": old_plan_id,
                "new_plan_id": str(new_plan["plan_id"]), "replan_seq": seq,
                "reason": trigger_reason, "diff": diff}
    logger.info("[replan] 已生成第 %d 次修订提案 new_plan=%s（待用户批准）", seq, new_plan["plan_id"])
    return proposal
