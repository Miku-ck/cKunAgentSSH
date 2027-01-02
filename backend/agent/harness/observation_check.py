"""观测校验钩子（P1）— 循环内外部信号校验 + 有界局部修正。

与 ``agent/reflection.py`` 的分工：那边是运行结束后对 trace 打分（事后复盘，
不调 LLM 的规则评分）；本模块在每次工具返回、Observation 进入上下文之前做
确定性校验，输入只有可核验的外部信号（远端退出码、stderr、error_kind、
参数校验错误），零 LLM 调用，状态全部存 ``ctx.metadata`` 按 run 隔离。

它补的两处空白：
1. 「远端命令已执行但退出码非 0」（输出含 ``[exit_code=N]`` 哨兵）此前会被
   ErrorClassifier 按 error 文案归成 INVALID_ARGS —— 既把 stderr 说明的命令失败
   误报成「参数错误」，又计入连续参数错误熔断（3 次探针失败就物理禁工具）。
   这里识别为独立的远端失败信号：不计参数错、不触发参数错熔断，反馈按退出码/
   stderr 说真话（与 remote_protocol.remote_parts 的拆分口径同源）。
2. 可局部修正的失败给出带实际观测证据的修正提示（第 1/2、2/2 次），同一工具
   同类信号局部修正 ``MAX_LOCAL_CORRECTIONS`` 次仍失败 → 置
   ``observation_escalation`` 标记，由 ``intent_router.should_reroute`` 在既有
   滞回（只升不降、次数封顶）下升级；与连败计数去重：连败路径已触发时不再追加
   独立原因，避免同一失败被两条通道各触发一次升级。

不新增 SSE 事件类型、不改跨端契约字段；结果只体现在工具结果正文与既有
route_decision.reason_codes 上。
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional, TYPE_CHECKING

from agent.prompt_safety import clean_memory_item
from agent.remote_protocol import has_exit_sentinel, remote_parts

from .contracts import ErrorType

if TYPE_CHECKING:
    from .contracts import RunContext, ToolResult

logger = logging.getLogger(__name__)

# 同一工具同一失败信号允许的局部修正次数；耗尽后交给 should_reroute 升级
MAX_LOCAL_CORRECTIONS = 2

# ctx.metadata 键（单一事实源，intent_router 经 consume 函数读取，不手抄字面量）
META_CORRECTIONS = "observation_corrections"
META_ESCALATION = "observation_escalation"
# 确定性重复调用 / 连续无进展信号（供即时反思与提示注入消费）
META_CALL_PATTERN = "observation_call_pattern"
META_NO_PROGRESS = "observation_no_progress"

# 同一工具同参数连续调用达到该次数 → 提示停止原样重试
REPEAT_CALL_THRESHOLD = 3
# 连续工具失败（无成功进展）达到该次数 → 提示换路径或如实说明阻塞
NO_PROGRESS_FAIL_THRESHOLD = 3

_SNIPPET_LIMIT = 160


def _snippet(text: str) -> str:
    """远端回显清洗成单行短摘录：去控制字符、压平换行、方括号全角（防伪造段头）。"""
    cleaned = clean_memory_item(text or "")
    if len(cleaned) > _SNIPPET_LIMIT:
        return cleaned[:_SNIPPET_LIMIT] + "…"
    return cleaned


def is_remote_execution_failure(result: "ToolResult") -> bool:
    """工具失败是否来自「远端命令已执行/已发出」的通道。

    判据与 remote_protocol 一致：输出含退出码哨兵，或 error 是 shell_exec 的
    ``exit_code=N``（含 ``exit_code=None`` = 通道未拿到退出码）。
    """
    if getattr(result, "success", True):
        return False
    out = str(getattr(result, "output", "") or "")
    err = str(getattr(result, "error", "") or "")
    return has_exit_sentinel(out) or err.startswith("exit_code=")


def _remote_signal(result: "ToolResult") -> tuple[str, Optional[int], str]:
    """(signal, rc, stderr 摘录)；rc=None 表示没拿到远端退出码。"""
    out = str(getattr(result, "output", "") or "")
    err = str(getattr(result, "error", "") or "")
    if has_exit_sentinel(out):
        _stdout, stderr, rc = remote_parts(out)
        if rc is None:
            signal = "remote_exit_unknown"
        elif rc == 0:
            signal = "remote_zero_but_failed"
        else:
            signal = "remote_nonzero_exit"
        return signal, rc, _snippet(stderr)
    # 无哨兵但 error 形如 exit_code=127 / exit_code=None
    raw = err.split("=", 1)[1].strip() if "=" in err else ""
    try:
        rc = int(raw)
    except ValueError:
        rc = None
    if rc is None:
        return "remote_exit_unknown", None, ""
    if rc == 0:
        return "remote_zero_but_failed", 0, ""
    return "remote_nonzero_exit", rc, ""


def _budgeted_hint(ctx: "RunContext", tool_name: str, signal: str, body: str) -> str:
    """按「工具:信号」计数的有界修正提示；耗尽时置 escalation 标记供重路由消费。"""
    meta = ctx.metadata
    state = meta.get(META_CORRECTIONS)
    if not isinstance(state, dict):
        state = {}
        meta[META_CORRECTIONS] = state
    key = f"{tool_name}:{signal}"
    attempt = int(state.get(key) or 0) + 1
    state[key] = attempt
    if attempt <= MAX_LOCAL_CORRECTIONS:
        return f"[观测校验] 第 {attempt}/{MAX_LOCAL_CORRECTIONS} 次局部修正：{body}"
    if attempt == MAX_LOCAL_CORRECTIONS + 1:
        meta[META_ESCALATION] = {
            "tool": tool_name,
            "signal": signal,
            "attempts": attempt,
            "iteration": int(getattr(ctx, "iteration", 0) or 0),
        }
        logger.info(
            "观测局部修正耗尽：tool=%s signal=%s attempts=%d run=%s",
            tool_name, signal, attempt, getattr(ctx, "run_id", ""),
        )
    return (
        f"[观测校验] 工具 {tool_name} 同类失败已局部修正 {MAX_LOCAL_CORRECTIONS} 次仍未解决，"
        "停止原样重试：改用其他工具或参数路径，或基于已有观测如实说明阻塞与所需人工协助。"
    )


def build_remote_observation_feedback(
    tool_name: str, result: "ToolResult", ctx: "RunContext",
) -> str:
    """远端执行类失败的反馈正文（替代会误标「参数错误」的通用文案）+ 修正提示。"""
    signal, rc, stderr = _remote_signal(result)
    if signal == "remote_nonzero_exit":
        base = (
            f"工具 {tool_name} 已在远端执行，但退出码为 {rc}"
            "（属于执行后失败，不是参数格式错误）。"
        )
        if stderr:
            base += f"\n远端 stderr：{stderr}"
        body = (
            "这是命令已执行但结果失败：依据退出码与 stderr 修正命令本身后再试，"
            "不要原样重放同一命令；若为 grep/test 等探针的无匹配，属正常探测结果，"
            "直接记录结论继续判断。"
        )
    elif signal == "remote_exit_unknown":
        base = f"工具 {tool_name} 未取得远端退出码（通道未确认命令执行完成）。"
        body = (
            "未拿到退出码意味着命令是否已执行不确定：先确认 SSH 会话/连接状态，"
            "写操作不要盲目重放，必要时先用只读方式核实当前状态。"
        )
    else:  # remote_zero_but_failed
        reason = str(getattr(result, "error", "") or "").strip() or "本地判定失败"
        base = f"工具 {tool_name} 远端命令退出码为 0，但本地判定执行失败：{_snippet(reason)}"
        body = (
            "远端已执行成功但本地失败（可能是后处理/校验/策略拦截）："
            "按错误说明处理，不要重复执行同一写操作。"
        )
    return base + "\n" + _budgeted_hint(ctx, tool_name, signal, body)


def build_local_correction_hint(
    tool_name: str, error_type: Optional[ErrorType], ctx: "RunContext",
) -> str:
    """非远端类失败（参数非法）的局部修正提示；其余类型交给既有错误反馈。"""
    if error_type != ErrorType.INVALID_ARGS:
        return ""
    body = (
        "工具参数不合法：只修正缺失或格式错误的参数后重试同一工具；"
        "若无法确定正确参数，改用其他工具或直接向用户说明缺什么，不要原样重放。"
    )
    return _budgeted_hint(ctx, tool_name, "invalid_args", body)


def note_observation_success(tool_name: str, ctx: "RunContext") -> None:
    """该工具成功 → 清掉它的修正计数；若挂起的升级标记正是它，一并解除。"""
    meta = ctx.metadata
    state = meta.get(META_CORRECTIONS)
    if isinstance(state, dict):
        prefix = f"{tool_name}:"
        for key in [k for k in state if k.startswith(prefix)]:
            state.pop(key, None)
    esc = meta.get(META_ESCALATION)
    if isinstance(esc, dict) and esc.get("tool") == tool_name:
        meta.pop(META_ESCALATION, None)


def consume_observation_escalation(ctx: "RunContext") -> bool:
    """读取并清除挂起的升级标记（一次性消费，避免同一失败重复触发升级）。"""
    meta = getattr(ctx, "metadata", None)
    if not isinstance(meta, dict):
        return False
    return bool(meta.pop(META_ESCALATION, None))


def _call_signature(tool_name: str, args: Any) -> str:
    """工具调用签名（工具名 + 归一化参数），用于确定性重复检测。"""
    try:
        raw = json.dumps(args if args is not None else {}, sort_keys=True,
                         ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        raw = str(args)
    return f"{tool_name}:{raw[:240]}"


def _active_args(ctx: "RunContext") -> Any:
    """取当前工具调用参数（driver 在串行/并行检查前写入 active_tool_call）。"""
    active = getattr(ctx, "active_tool_call", None)
    if isinstance(active, dict):
        return active.get("args")
    return None


def note_tool_call_pattern(tool_name: str, args: Any, success: bool,
                           ctx: "RunContext") -> str:
    """确定性 L1 观测信号：重复调用 / 连续无进展。

    纯规则、零 LLM、按 run 存 ctx.metadata；只在阈值触发的那一次返回提示，
    避免同一信号每轮刷屏。返回空串表示无新信号。
    """
    meta = ctx.metadata
    sig = _call_signature(tool_name, args)
    state = meta.get(META_CALL_PATTERN)
    if not isinstance(state, dict):
        state = {}
        meta[META_CALL_PATTERN] = state
    hints: list[str] = []

    if state.get("sig") == sig:
        state["count"] = int(state.get("count") or 0) + 1
    else:
        state["sig"] = sig
        state["count"] = 1
    count = int(state.get("count") or 0)
    if count == REPEAT_CALL_THRESHOLD:
        hints.append(
            f"[观测校验] 同一工具与相同参数（{tool_name}）已连续调用 {count} 次："
            "停止原样重试，换用不同参数/工具，或基于已有观测给出结论。"
        )

    if success:
        meta[META_NO_PROGRESS] = 0
    else:
        fails = int(meta.get(META_NO_PROGRESS) or 0) + 1
        meta[META_NO_PROGRESS] = fails
        if fails == NO_PROGRESS_FAIL_THRESHOLD:
            hints.append(
                f"[观测校验] 已连续 {fails} 次工具调用失败且无新进展："
                "停止重复同类尝试，改用其他工具或参数路径，或如实说明阻塞与所需人工协助。"
            )
    return "\n".join(hints)


def recent_observation_signals(ctx: "RunContext") -> dict[str, Any]:
    """读取当前 run 的确定性观测信号快照（供任务内即时反思判断是否触发）。"""
    meta = getattr(ctx, "metadata", None)
    if not isinstance(meta, dict):
        return {"repeat_calls": 0, "consecutive_failures": 0, "corrections": 0}
    pattern = meta.get(META_CALL_PATTERN)
    corrections = meta.get(META_CORRECTIONS)
    return {
        "repeat_calls": int(pattern.get("count") or 0) if isinstance(pattern, dict) else 0,
        "consecutive_failures": int(meta.get(META_NO_PROGRESS) or 0),
        "corrections": len(corrections) if isinstance(corrections, dict) else 0,
    }
