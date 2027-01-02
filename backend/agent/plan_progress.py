"""Plan 进度同源 — 工具活动归属、activity 落库、全量进度快照与大改判定。

单一数据链：模型步骤状态由 plan_step / plan_write 落 SQLite，工具执行活动由
Saddle 追加到 ``ctx.metadata['_plan_obs_buf']``（纯内存、无 IO），在
POST_TOOL_CALL 串行段由 ``sync_plan_progress`` 统一批量落 ``activity_json``
并发出携带完整 steps 的 ``goal_plan_progress`` snapshot 事件。

归属激活边界：只有本轮是计划执行轮（``plan_active_turn``，如用户确认后执行 /
手写步骤 / execute_plan_id 入口）或本轮模型已调用过 plan 工具
（``_plan_touched_in_run``）时才认领与归属步骤，避免无关问答 run 污染旧计划。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

_SKIP_ACTIVITY_TOOLS = frozenset({"plan_write", "plan_step", "goal_propose", "load_skill"})
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HOST_KV_RE = re.compile(r"(?:\bhost\s*[:=]\s*|主机\s*[:：]\s*)([A-Za-z0-9._-]{1,64})", re.I)
_OBS_BUF_CAP = 60
_TERMINAL = ("completed", "skipped")


def extract_hosts(text: str) -> set[str]:
    """提取显式主机标识（IPv4 / host= / 主机:），避免误判普通英文单词。"""
    if not text:
        return set()
    hosts = {
        ip for ip in _IP_RE.findall(text)
        if all(0 <= int(seg) <= 255 for seg in ip.split("."))
    }
    hosts.update(m.group(1) for m in _HOST_KV_RE.finditer(text))
    return hosts


def is_major_change(old_steps: list[dict[str, Any]], new_items: list[dict[str, Any]],
                    goal_text: str = "", target_host: str = "") -> tuple[bool, str]:
    """大改判定：① 新步骤主机超出原计划+goal 已涉及集合；② 已完成≥2 且未完成标题替换率>60%。"""
    known: set[str] = set()
    for s in old_steps:
        known |= extract_hosts(f"{s.get('title') or ''} {s.get('detail') or ''}")
    known |= extract_hosts(goal_text or "")
    if target_host:
        known.add(str(target_host).strip())
    new_text = " ".join(f"{i.get('title') or ''} {i.get('detail') or ''}" for i in new_items)
    new_hosts = extract_hosts(new_text)
    if known and new_hosts - known:
        added = sorted(new_hosts - known)
        return True, f"目标主机范围新增：{'、'.join(added[:5])}"

    done_count = sum(1 for s in old_steps if s.get("status") == "completed")
    old_open_titles = {str(s.get("title") or "") for s in old_steps if s.get("status") not in _TERMINAL}
    new_open_titles = {str(i.get("title") or "") for i in new_items}
    if done_count >= 2 and old_open_titles:
        removed = old_open_titles - new_open_titles
        ratio = len(removed) / len(old_open_titles)
        if ratio > 0.6:
            return True, f"已完成 {done_count} 步后未完成步骤替换比例达 {int(round(ratio * 100))}%"
    return False, ""


def _summary_of(tool_name: str, args: dict[str, Any] | None) -> str:
    a = args if isinstance(args, dict) else {}
    cmd = a.get("command") or a.get("cmd")
    if cmd:
        text = str(cmd).strip().splitlines()[0].strip()
        return text[:120]
    for key in ("path", "file_path", "host", "target_host", "query", "url"):
        if a.get(key):
            return f"{tool_name} {str(a[key]).strip()[:80]}"[:120]
    return str(tool_name)[:120]


def record_plan_activity(ctx: Any, tool_name: str, args: dict[str, Any] | None,
                         success: bool, output: str, error: str = "",
                         pending_delivery: bool = False) -> None:
    """Saddle 内同步调用：只往内存缓冲追加观测，不做任何 DB / 网络 IO。"""
    if pending_delivery or tool_name in _SKIP_ACTIVITY_TOOLS:
        return
    meta = getattr(ctx, "metadata", None)
    if not isinstance(meta, dict):
        return
    if not (meta.get("plan_active_turn") or meta.get("_plan_touched_in_run")):
        return
    buf = meta.setdefault("_plan_obs_buf", [])
    if isinstance(buf, list) and len(buf) < _OBS_BUF_CAP:
        buf.append({
            "tool": tool_name, "summary": _summary_of(tool_name, args),
            "success": bool(success), "ts": _utc_now_str(),
        })


def _utc_now_str() -> str:
    from db._util import _now
    return _now()


def build_step_evidence(step: dict[str, Any], note: str = "") -> str:
    """由真实工具 activity 拼 completed 证据（note 在前），无观测也有兜底文案。"""
    activity = step.get("activity") or []
    ok_lines = [str(a.get("summary") or "") for a in activity if a.get("summary")]
    parts: list[str] = []
    if (note or "").strip():
        parts.append(note.strip())
    if ok_lines:
        parts.append("；".join(ok_lines[-6:]))
    text = " — ".join(parts).strip()
    if len(text) > 600:
        text = text[:600]
    if not text:
        text = f"步骤「{step.get('title') or ''}」已执行完成"
    return text


def flush_obs_buffer(meta: dict[str, Any], plan_id: str, run_id: str = "") -> None:
    """把内存观测缓冲落到当前 in_progress 步骤（同步；供工具线程/线程池调用）。"""
    buf = meta.pop("_plan_obs_buf", None)
    if not buf or not plan_id:
        return
    from db import plan_store

    steps = plan_store.get_steps(plan_id)
    current = next((s for s in steps if s.get("status") == "in_progress"), None)
    if current is None:
        current = next((s for s in steps if s.get("status") == "pending"), None)
        if current is not None:
            updated, _ = plan_store.update_step_status(current["step_id"], "in_progress")
            if updated is not None:
                current = updated
    if current is None:
        return
    entries = list(buf)[:20]
    plan_store.append_step_activity({current["step_id"]: entries})
    meta["_current_step_no"] = int(current["ordinal"])
    meta["_plan_current_step_title"] = current["title"]


async def sync_plan_progress(ctx: Any, *, force: bool = False) -> dict[str, Any] | None:
    """POST_TOOL_CALL 串行段调用：落 activity + 惰性认领步骤 + 刷新 metadata，返回快照。"""
    meta = getattr(ctx, "metadata", None)
    if not isinstance(meta, dict) or not ctx.conversation_id:
        return None
    active_turn = bool(meta.get("plan_active_turn") or meta.get("_plan_touched_in_run"))
    has_obs = bool(meta.get("_plan_obs_buf"))
    if not force and not has_obs and not meta.get("_plan_dirty"):
        return None
    return await asyncio.to_thread(
        _sync_snapshot, ctx.conversation_id, meta, active_turn, ctx.run_id,
        int(ctx.iteration or 0),
    )


def _sync_snapshot(conversation_id: str, meta: dict[str, Any], active_turn: bool,
                   run_id: str, iteration: int) -> dict[str, Any] | None:
    from db import plan_store

    plan = plan_store.get_active_plan(conversation_id)
    if plan and plan.get("status") in ("active", "approved") and active_turn:
        plan_id = plan["plan_id"]
        flush_obs_buffer(meta, plan_id, run_id)
        steps = plan_store.get_steps(plan_id)
        current = next((s for s in steps if s.get("status") == "in_progress"), None)
        if current is None and not any(s.get("status") == "pending" for s in steps):
            meta["_current_step_no"] = 0
            meta["_plan_current_step_title"] = ""
        elif current is None:
            first = next(s for s in steps if s.get("status") == "pending")
            updated, _ = plan_store.update_step_status(first["step_id"], "in_progress")
            if updated is not None:
                meta["_current_step_no"] = int(updated["ordinal"])
                meta["_plan_current_step_title"] = updated["title"]
        else:
            meta["_current_step_no"] = int(current["ordinal"])
            meta["_plan_current_step_title"] = current["title"]
        meta["_gp_plan_id"] = plan_id
        meta["_gp_plan_version"] = int(plan.get("version") or 0)
    meta["_plan_dirty"] = False
    return plan_store.get_snapshot(conversation_id)


def prime_current_step(meta: dict[str, Any], plan_id: str) -> None:
    """纯读当前 in_progress（无则首个 pending）步骤序号写入 metadata，供首批 tool_call_start 归属。

    只写内存指针、不改库内步骤状态；步骤惰性认领仍由 POST_TOOL_CALL 的 sync_plan_progress 完成。
    """
    if not isinstance(meta, dict) or not plan_id:
        return
    try:
        from db import plan_store
        steps = plan_store.get_steps(plan_id)
    except Exception as e:
        logger.debug("[plan] 读取当前步骤序号失败（不影响 run）plan_id=%s: %s", plan_id, e)
        return
    current = next(
        (s for s in steps if s.get("status") == "in_progress"),
        next((s for s in steps if s.get("status") == "pending"), None),
    )
    if current is not None:
        meta["_current_step_no"] = int(current["ordinal"])
        meta["_plan_current_step_title"] = str(current["title"] or "")


def plan_wrapup_prompt(ctx: Any) -> str:
    """收尾一次轻对账：执行轮仍有 in_progress 步骤时给一次提示（每 run 至多一次）。"""
    meta = getattr(ctx, "metadata", None)
    if not isinstance(meta, dict) or meta.get("_plan_wrap_checked"):
        return ""
    if not (meta.get("plan_active_turn") or meta.get("_plan_touched_in_run")):
        return ""
    step_no = int(meta.get("_current_step_no") or 0)
    title = str(meta.get("_plan_current_step_title") or "")
    if step_no <= 0 or meta.get("plan_completed_in_run"):
        return ""
    meta["_plan_wrap_checked"] = True
    return (
        f"[计划进度对账] 当前第 {step_no} 步「{title}」仍处于进行中状态。"
        "若该步实际已完成，请调用 plan_step 将其更新为 completed（note 可补一句结果说明）；"
        "若确实未完成或受阻，请如实说明剩余工作与原因后再结束。"
    )
