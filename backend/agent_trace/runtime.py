"""轨迹运行时注册中心与 ContextVar 传播。

接线点：
- ``Harness.run()`` 启动时调用 ``on_harness_start(ctx)``，每 yield 一条事件前调用
  ``on_harness_event(ctx, event)``，finally 中调用 ``on_harness_end(ctx)``；
- ``Stirrups.call_llm()`` 通过 ``llm_span(ctx, messages, tools)`` 直插 LLM Span；
- ContextVar 栈在 asyncio 任务间按创建时快照继承：并行只读工具各自携带正确父上下文，
  互不串栈。
"""
from __future__ import annotations

import contextvars
import logging
import threading
from typing import Any

from .model import TERMINAL_TRACE_STATUSES
from .session import TraceRunSession

logger = logging.getLogger(__name__)

_span_stack: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "agent_trace_span_stack", default=()
)

_sessions: dict[str, TraceRunSession] = {}
_lock = threading.RLock()


def current_span_id() -> str | None:
    stack = _span_stack.get()
    return stack[-1] if stack else None


def push_span(span_id: str) -> contextvars.Token:
    return _span_stack.set(_span_stack.get() + (span_id,))


def pop_span(token: contextvars.Token) -> None:
    try:
        _span_stack.reset(token)
    except (ValueError, RuntimeError) as e:
        # token 跨 context 边界（如不同 task 间手动传递）时重置为空栈兜底
        logger.debug("ContextVar token reset 跨上下文，回退空栈: %s", e)
        _span_stack.set(())


def get_session(run_id: str) -> TraceRunSession | None:
    with _lock:
        return _sessions.get(run_id)


def start_run(run_id: str, goal: str = "", model: str = "",
              conversation_id: str = "", meta: dict | None = None) -> TraceRunSession:
    with _lock:
        existing = _sessions.get(run_id)
        if existing is not None:
            existing._closed = False
            existing.trace["status"] = "running"
            existing.trace["end_ms"] = None
            existing._submit_trace()
            return existing
        sess = TraceRunSession(run_id, goal=goal, model=model,
                               conversation_id=conversation_id, meta=meta)
        try:
            from . import store
            prev_seq = store.max_span_seq(run_id)
            prev_trace = store.get_trace(run_id)
            if prev_seq > 0:
                sess._seq = prev_seq
            if prev_trace and prev_trace.get("start_ms"):
                # 同一 run_id 挂起恢复：保留最初 start_ms，瀑布偏移量连续
                sess.trace["start_ms"] = int(prev_trace["start_ms"])
                sess.trace["forked_from"] = sess.trace["forked_from"] or prev_trace.get("forked_from", "")
        except Exception as e:
            logger.debug("读取历史 seq/start_ms 跳过（新 run 无需）: %s", e)
        _sessions[run_id] = sess
        return sess


def end_session_registry(run_id: str) -> None:
    with _lock:
        _sessions.pop(run_id, None)


def _ctx_permission_mode(ctx: Any) -> str:
    md = getattr(ctx, "metadata", None) or {}
    for k in ("permission_mode", "permission_mode_key"):
        if md.get(k):
            return str(md[k])
    # reins.plan_mode.MODE_KEY 的实际键值（延迟读取避免顶层导入 harness）
    try:
        from agent.harness.reins.plan_mode import MODE_KEY
        return str(md.get(MODE_KEY) or "normal")
    except Exception:
        return ""


def on_harness_start(ctx: Any) -> None:
    """在 Harness.run() 构建完 RunContext 后调用。"""
    try:
        run_id = str(getattr(ctx, "run_id", "") or "")
        if not run_id:
            return
        start_run(
            run_id,
            goal=str(getattr(ctx, "task", "") or ""),
            model=str(getattr(ctx, "llm_model", "") or ""),
            conversation_id=str(getattr(ctx, "conversation_id", "") or ""),
            meta={
                "permission_mode": _ctx_permission_mode(ctx),
                "environment": str(getattr(ctx, "environment", "") or ""),
                "tags": [],
            },
        )
    except Exception as e:
        logger.warning("轨迹 on_harness_start 失败（fail-open）: %s", e)


def on_harness_event(ctx: Any, event: Any) -> None:
    """在 Harness.run() yield 每条 TraceEvent 前调用（同步、非阻塞）。"""
    run_id = str(getattr(ctx, "run_id", "") or getattr(event, "run_id", "") or "")
    if not run_id:
        return
    try:
        sess = get_session(run_id)
        if sess is None:
            sess = start_run(run_id, goal=str(getattr(ctx, "task", "") or ""),
                             model=str(getattr(ctx, "llm_model", "") or ""),
                             conversation_id=str(getattr(ctx, "conversation_id", "") or ""))
        sess.observe(event)
    except Exception as e:
        logger.warning("轨迹 on_harness_event 失败（fail-open）: %s", e)


def on_harness_end(ctx: Any) -> None:
    """在 Harness.run() 的 finally 中调用：兜底关闭未收到 done 的断连/取消/异常 run。"""
    run_id = str(getattr(ctx, "run_id", "") or "")
    if not run_id:
        return
    try:
        sess = get_session(run_id)
        if sess is None or sess._closed:
            end_session_registry(run_id)
            return
        st = getattr(getattr(ctx, "state", None), "value", str(getattr(ctx, "state", "failed")))
        suspended = st == "waiting_confirmation" or sess.trace.get("status") == "waiting_confirmation"
        interrupted = (not suspended) and (st not in TERMINAL_TRACE_STATUSES and st != "completed")
        mapped_state = "waiting_confirmation" if suspended else ("cancelled" if st == "cancelled" else st)
        sess.finish(mapped_state, interrupted=interrupted)
    except Exception as e:
        logger.warning("轨迹 on_harness_end 收尾失败: %s", e)
    finally:
        end_session_registry(run_id)


def record_thought_span(ctx: Any, name: str, content: str,
                        meta: dict | None = None) -> str:
    """在已跟踪 run 的当前 Span 下记录一条 thought Span；未跟踪时静默跳过。"""
    try:
        run_id = str(getattr(ctx, "run_id", "") or "")
        sess = get_session(run_id)
        if sess is None:
            return ""
        return sess.add_thought_span(
            name, content, int(getattr(ctx, "iteration", 0) or 0),
            meta=meta, parent_id=current_span_id(),
        )
    except Exception as e:
        logger.debug("记录 thought Span 失败（跳过）: %s", e)
        return ""


def llm_span(ctx: Any, messages: list, tools: list):
    """返回 LLMSpanHandle 上下文管理器（未处于已跟踪 run 时返回安全空句柄）。"""
    from .session import LLMSpanHandle

    run_id = str(getattr(ctx, "run_id", "") or "")
    sess = get_session(run_id)
    model = str(getattr(ctx, "llm_model", "") or "")
    cfg = getattr(ctx, "config", None)
    ctx_meta = {
        "iteration": int(getattr(ctx, "iteration", 0) or 0),
        "temperature": getattr(cfg, "temperature", None),
        "top_p": getattr(cfg, "top_p", None),
        "reasoning_budget": getattr(cfg, "max_reasoning_tokens", None),
    }
    meta = getattr(ctx, "metadata", None)
    if isinstance(meta, dict) and meta.get("system_prompt_manifest"):
        ctx_meta["system_prompt_manifest"] = meta["system_prompt_manifest"]
    return LLMSpanHandle(sess, model, list(messages or []), list(tools or []), ctx_meta)
