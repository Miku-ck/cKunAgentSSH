"""单次运行的轨迹会话：把运行期 TraceEvent 翻译为 Span 树，并捕获 LLM 调用 Span。

不 import agent.harness（鸭子类型读取 TraceEvent 属性，避免循环依赖与启动导入膨胀）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any

from . import store
from .model import new_span_id, now_ms, preview_of
from .redact import redact_value

logger = logging.getLogger(__name__)

_TERMINAL_FROM_STATE = {
    "completed": "success",
    "failed": "failed",
    "cancelled": "cancelled",
    "max_reached": "max_reached",
    "human_help": "human_help",
    "waiting_confirmation": "waiting_confirmation",
}

_PERMISSION_MODE_KEY = "permission_mode"


class TraceRunSession:
    """一个 run_id 对应一个 Trace 会话；内部维护 Span 字典与精确工具配对。"""

    def __init__(self, run_id: str, goal: str = "", model: str = "",
                 conversation_id: str = "", meta: dict | None = None,
                 collector: Any = None) -> None:
        from .collector import get_collector

        self.collector = collector or get_collector()
        self.trace_id = run_id
        self._lock = threading.RLock()
        self._seq = 0
        self.spans: dict[str, dict] = {}
        self.tool_span_by_tc: dict[str, str] = {}   # tool_call_id -> span_id（全程保留用于嵌套 parent）
        self.open_tool_sids: list[str] = []         # 在途 tool span_id 列表（FIFO 兜底）
        self.open_human_sids: list[str] = []
        self._content_tail: list[str] = []
        self._content_chars = 0
        self._reasoning_parts: list[str] = []
        self._reasoning_start = 0
        self._reasoning_end = 0
        self._reasoning_iter = 0
        self._plan_sid: str | None = None
        self._last_llm_sid: str | None = None
        self._cost_snapshot: dict = {}
        self._state_history: list = []
        self._closed = False

        meta = meta or {}
        start = now_ms()
        self.trace: dict = {
            "trace_id": run_id,
            "conversation_id": conversation_id,
            "goal": goal,
            "status": "running",
            "model": model,
            "agent_version": str(meta.get("agent_version") or "harness"),
            "permission_mode": str(meta.get("permission_mode") or meta.get(_PERMISSION_MODE_KEY) or ""),
            "environment": str(meta.get("environment") or ""),
            "tags": list(meta.get("tags") or []),
            "tokens_in": 0, "tokens_out": 0, "tokens_reasoning": 0,
            "cost_usd": 0.0, "duration_ms": 0,
            "span_count": 0, "tool_count": 0, "tool_fail_count": 0, "llm_count": 0,
            "dropped_events": 0, "score": None, "feedback": "",
            "final_output": "", "error": "",
            "forked_from": str(meta.get("forked_from") or ""),
            "fork_span_id": str(meta.get("fork_span_id") or ""),
            "start_ms": start, "end_ms": None,
            "created_at": store._iso_now(), "updated_at": store._iso_now(),
        }
        self.collector.submit_trace(self.trace)

    # ── Span 基础构造与写入 ───────────────────────────────────────────────

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _new_span(self, span_type: str, name: str, input_val: Any = None,
                  parent_id: str | None = None, start_ms: int | None = None,
                  model: str = "", meta: dict | None = None) -> dict:
        # 入 Span 即脱敏并深拷贝（max_items 放宽避免长会话 messages/tools 被 400 条截断），
        # 保证后续会话原地 extend/mutate 入参时，已建 Span 与 live 镜像绝不随之变化。
        clean_in = redact_value(input_val, max_items=2000)
        s = {
            "span_id": new_span_id(),
            "trace_id": self.trace_id,
            "parent_id": parent_id or None,
            "seq": self._next_seq(),
            "span_type": span_type,
            "name": name,
            "status": "running",
            "start_ms": int(start_ms if start_ms is not None else now_ms()),
            "end_ms": None,
            "duration_ms": 0,
            "model": model,
            "tokens_in": 0, "tokens_out": 0, "tokens_reasoning": 0, "cost_usd": 0.0,
            "input": clean_in, "output": None,
            "input_preview": preview_of(clean_in, 140),
            "output_preview": "",
            "error": "", "state_diff": [], "meta": redact_value(meta or {}),
            "thumb": None, "annotation": "",
        }
        self.spans[s["span_id"]] = s
        return s

    def _submit_span(self, s: dict, notify: str = "") -> None:
        self.collector.submit_span(s, notify=notify)

    def _add_event(self, span_id: str, event_type: str, text: str,
                   payload: dict | None = None, ts_ms: int | None = None) -> None:
        self.collector.submit_event({
            "trace_id": self.trace_id,
            "span_id": span_id or "",
            "ts_ms": int(ts_ms if ts_ms is not None else now_ms()),
            "event_type": event_type,
            "text": text,
            "payload": payload or {},
        })

    def _close_span(self, s: dict, output: Any = None, status: str = "success",
                    error: str = "", duration_ms: int | None = None,
                    end_ms: int | None = None, notify: str = "span.finished") -> None:
        end = int(end_ms if end_ms is not None else now_ms())
        dur = int(duration_ms if duration_ms is not None else max(0, end - s["start_ms"]))
        s["end_ms"] = end
        s["duration_ms"] = dur
        s["status"] = status
        s["output"] = redact_value(output)
        s["output_preview"] = preview_of(output, 140)
        s["error"] = str(error or "")[:4000]
        # 更新过 output，清掉 output 序列化缓存
        s.pop("_output_prep", None)
        self._submit_span(s, notify=notify)

    def _submit_trace(self) -> None:
        self.trace["updated_at"] = store._iso_now()
        self.collector.submit_trace(dict(self.trace))

    # ── 工具与人工配对辅助 ────────────────────────────────────────────────

    def _find_open_tool(self, tc_id: str, tool_name: str) -> str | None:
        if tc_id:
            sid = self.tool_span_by_tc.get(tc_id)
            if sid and self.spans.get(sid, {}).get("status") == "running":
                self.open_tool_sids = [x for x in self.open_tool_sids if x != sid]
                return sid
        for i, sid in enumerate(self.open_tool_sids):
            s = self.spans[sid]
            if s.get("name") == tool_name and tool_name:
                self.open_tool_sids.pop(i)
                return sid
        if self.open_tool_sids:
            return self.open_tool_sids.pop(0)
        return None

    def _resolve_approvals_on_proceed(self) -> None:
        """工具开始执行说明此前等待的人工授权已放行（或非阻塞审批流）。"""
        while self.open_human_sids:
            sid = self.open_human_sids.pop(0)
            hs = self.spans.get(sid)
            if hs and hs.get("status") == "running" and hs.get("span_type") == "human":
                out = dict(hs.get("meta") or {})
                self._close_span(hs, output={"resolved": True, "tool": hs.get("name")},
                                 status="success")
                self._add_event(sid, "approval", "人工确认完成，继续执行", out)

    # ── 事件入口 ──────────────────────────────────────────────────────────

    def observe(self, ev: Any) -> None:
        """消费一条 TraceEvent（鸭子类型）。绝不向运行主链路抛异常。"""
        try:
            kind = str(getattr(ev, "kind", "") or "")
            payload = getattr(ev, "payload", None)
            if not isinstance(payload, dict):
                payload = {}
            iteration = int(getattr(ev, "iteration", 0) or 0)
            with self._lock:
                if self._closed:
                    return
                handler = getattr(self, f"_on_{kind}", None)
                if handler is not None:
                    handler(payload, iteration, ev)
        except Exception as e:
            logger.warning("轨迹事件翻译失败（fail-open，kind 降级跳过）: %s", e)

    def _on_tool_call_start(self, payload: dict, iteration: int, ev: Any) -> None:
        tool_name = str(payload.get("tool") or "tool")
        tc_id = str(payload.get("tool_call_id") or "")
        if tc_id and self.tool_span_by_tc.get(tc_id):
            # 同一 tool_call_id 重复 start 视为幂等
            return
        self._resolve_approvals_on_proceed()
        self._flush_reasoning()
        parent_id = None
        p_tc = str(getattr(ev, "parent_span_id", "") or "")
        if p_tc and p_tc in self.tool_span_by_tc:
            candidate = self.tool_span_by_tc[p_tc]
            if self.spans.get(candidate, {}).get("status") == "running":
                parent_id = candidate
        if parent_id is None and self._last_llm_sid in self.spans:
            # 本轮工具调用归属最近那次发起它的 LLM Span（瀑布上聚成一轮）
            parent_id = self._last_llm_sid

        s = self._new_span(
            "tool", tool_name, input_val=payload.get("args", {}),
            parent_id=parent_id, model="",
            meta={
                "tool_call_id": tc_id,
                "iteration": iteration,
                "tool_name": tool_name,
                "source": str(getattr(ev, "source", "driver")),
            },
        )
        if tc_id:
            self.tool_span_by_tc[tc_id] = s["span_id"]
        self.open_tool_sids.append(s["span_id"])
        self._submit_span(s, notify="span.started")

        try:
            args_json = json.dumps(payload.get("args", {}), ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            args_json = "{}"
        # 写 tool_calls 兼容行所需的 run_id 取 trace_id；迭代号沿用驱动原 iteration 字段，
        # 与旧接口行内容保持一致（展示「第 N 步」时由读取侧处理）。
        self.collector.submit_compat({
            "op": "add", "span_id": s["span_id"], "run_id": self.trace_id,
            "iteration": iteration, "tool_name": tool_name, "arguments": args_json,
        })
        self._recompute_stats()
        self._submit_trace()

    def _on_tool_call_result(self, payload: dict, iteration: int, ev: Any) -> None:
        tool_name = str(payload.get("tool") or "")
        tc_id = str(payload.get("tool_call_id") or "")
        sid = self._find_open_tool(tc_id, tool_name)
        result_raw = payload.get("result", "")
        ok = bool(payload.get("success", True))
        dur = payload.get("duration_ms")

        if sid is not None:
            s = self.spans[sid]
            d_ms = int(dur if dur is not None else max(0, now_ms() - s["start_ms"]))
            if d_ms <= 0 and not payload.get("skipped"):
                d_ms = max(0, now_ms() - s["start_ms"])
            out_val = result_raw if isinstance(result_raw, (str, dict, list, int, float, bool)) else str(result_raw)
            s["meta"]["duration_reported"] = dur is not None
            if payload.get("skipped"):
                s["meta"]["skipped"] = True
                s["meta"]["skip_reason"] = payload.get("skip_reason", "")
            self._close_span(
                s, output=out_val, status="success" if ok else "failed",
                error="" if ok else str(out_val)[:2000], duration_ms=d_ms,
                end_ms=s["start_ms"] + d_ms,
            )
        else:
            # 无配对的迟到结果（如恢复场景）：仍落一条完整 Span 保留证据
            s = self._new_span("tool", tool_name or "tool", input_val={},
                               meta={"tool_call_id": tc_id, "iteration": iteration, "orphan_result": True})
            self._close_span(s, output=result_raw, status="success" if ok else "failed",
                             duration_ms=int(dur or 0))

        # 兼容旧 tool_calls 表：截断口径与旧实现逐字一致（5000 字 + truncated 标记）
        text = result_raw if isinstance(result_raw, str) else json.dumps(
            result_raw, ensure_ascii=False, default=str)
        truncated = len(text) > 5000
        legacy_text = text[:5000] + ("\n...[truncated]" if truncated else "")
        self.collector.submit_compat({
            "op": "update", "span_id": s["span_id"], "result": legacy_text,
            "success": ok, "duration_ms": int(dur if dur is not None else s["duration_ms"]),
        })
        self._recompute_stats()
        self._submit_trace()

    def _on_state(self, payload: dict, iteration: int, ev: Any) -> None:
        st = str(payload.get("state") or "")
        self.trace["status"] = "waiting_confirmation" if st == "waiting_confirmation" else "running"
        self._add_event("", "state", f"state={st} iter={iteration}",
                        {"state": st, "iteration": iteration, "cost": payload.get("cost")})
        if payload.get("cost") and not self._cost_snapshot:
            self._cost_snapshot.update(payload["cost"])
        self._submit_trace()

    def _on_content(self, payload: dict, iteration: int, ev: Any) -> None:
        chunk = str(payload.get("content") or "")
        if not chunk:
            return
        self._content_tail.append(chunk)
        self._content_chars += len(chunk)
        while self._content_chars > 200000 and len(self._content_tail) > 1:
            gone = self._content_tail.pop(0)
            self._content_chars -= len(gone)

    def _on_reasoning(self, payload: dict, iteration: int, ev: Any) -> None:
        chunk = str(payload.get("reasoning") or "")
        if not chunk:
            return
        if not self._reasoning_parts:
            self._reasoning_start = now_ms()
            self._reasoning_iter = iteration
        self._reasoning_parts.append(chunk)
        self._reasoning_end = now_ms()

    def _flush_reasoning(self, model: str = "", parent_id: str | None = None) -> None:
        if not self._reasoning_parts:
            return
        text = "".join(self._reasoning_parts)
        start = self._reasoning_start or now_ms()
        dur = max(1, (self._reasoning_end or start) - start)
        self._reasoning_parts = []
        s = self._new_span(
            "thought", f"reasoning.iter{self._reasoning_iter + 1}",
            input_val=None, parent_id=parent_id, start_ms=start, model=model,
            meta={"iteration": self._reasoning_iter, "chars": len(text)},
        )
        self._close_span(s, output=text, duration_ms=dur, end_ms=start + dur)

    def _on_intention(self, payload: dict, iteration: int, ev: Any) -> None:
        s = self._new_span("thought", "intention.classify", input_val={"task_excerpt": self.trace["goal"][:200]},
                           meta={"iteration": iteration})
        self._close_span(s, output=payload)

    def _on_permission_needed(self, payload: dict, iteration: int, ev: Any) -> None:
        tool = str(payload.get("tool") or "tool")
        s = self._new_span(
            "human", f"approval.{tool}",
            input_val={
                "tool": tool, "command": payload.get("command") or payload.get("normalized_command"),
                "normalized_command": payload.get("normalized_command"),
                "risk": payload.get("risk"), "message": payload.get("message"),
                "explain": payload.get("explain"), "environment": payload.get("environment"),
            },
            meta={"iteration": iteration, "phase": "waiting_user", "kind": "approval"},
        )
        self.open_human_sids.append(s["span_id"])
        self._submit_span(s, notify="span.started")
        self._add_event(s["span_id"], "approval", "发起人工审批，等待用户决策", {"risk": payload.get("risk")})

    def _on_permission_expired(self, payload: dict, iteration: int, ev: Any) -> None:
        tool = str(payload.get("tool") or "")
        target = None
        for sid in self.open_human_sids:
            if self.spans[sid].get("name") == f"approval.{tool}":
                target = sid
                break
        if target is None and self.open_human_sids:
            target = self.open_human_sids[0]
        if target:
            self.open_human_sids.remove(target)
            self._close_span(self.spans[target], output={"decision": "expired"},
                             status="failed", error="审批超时，按拒绝处理")
            self._add_event(target, "approval", "审批超时（permission_expired）")

    def _on_permission_explain(self, payload: dict, iteration: int, ev: Any) -> None:
        text = str(payload.get("explanation") or "")
        if not text:
            return
        sid = self.open_human_sids[-1] if self.open_human_sids else ""
        self._add_event(sid, "explain", text[:1000], {"command": payload.get("command", "")})

    def _on_clarification_needed(self, payload: dict, iteration: int, ev: Any) -> None:
        tool = str(payload.get("tool") or "clarification")
        s = self._new_span(
            "human", f"clarify.{tool}",
            input_val={"questions": payload.get("steps", []), "reason": payload.get("reason", "")},
            meta={"iteration": iteration, "phase": "waiting_user", "kind": "clarification"},
        )
        self.open_human_sids.append(s["span_id"])
        self._submit_span(s, notify="span.started")

    def _on_clarification_done(self, payload: dict, iteration: int, ev: Any) -> None:
        expired = bool(payload.get("expired"))
        for sid in list(self.open_human_sids):
            if self.spans[sid].get("span_type") == "human":
                self.open_human_sids.remove(sid)
                self._close_span(self.spans[sid], output={"expired": expired},
                                 status="failed" if expired else "success")

    def _on_plan_mode_block(self, payload: dict, iteration: int, ev: Any) -> None:
        s = self._new_span("guardrail", "plan_mode.block",
                           input_val={"tool": payload.get("tool")}, meta={"iteration": iteration})
        self._close_span(s, output={"allowed": False, "reason": payload.get("reason", "")},
                         status="failed", error=str(payload.get("reason", "")))

    def _on_budget_extended(self, payload: dict, iteration: int, ev: Any) -> None:
        s = self._new_span("guardrail", "budget.extend", input_val={"reason": "dynamic_budget"},
                           meta={"iteration": iteration})
        s["state_diff"] = [{
            "op": "replace", "path": "budget.max_iterations",
            "before": payload.get("initial"), "after": payload.get("extended_to"),
        }]
        self._close_span(s, output=payload)

    def _on_goal_plan_progress(self, payload: dict, iteration: int, ev: Any) -> None:
        s = None
        if self._plan_sid:
            s = self.spans.get(self._plan_sid)
        if s is None or s.get("status") != "running":
            s = self._new_span("plan", "goal_plan.progress", input_val={"mode": payload.get("mode")},
                               meta={"plan_progress": True})
            self._plan_sid = s["span_id"]
        prev_out = s.get("output") or {}
        s["state_diff"] = s.get("state_diff", [])[-40:]
        s["state_diff"].append({
            "op": "replace", "path": f"plan.{payload.get('step', 'progress')}",
            "before": prev_out.get("progress") if isinstance(prev_out, dict) else None,
            "after": payload.get("progress", payload),
        })
        s["output"] = redact_value(payload)
        s["output_preview"] = preview_of(payload, 140)
        s["duration_ms"] = max(0, now_ms() - s["start_ms"])
        s.pop("_output_prep", None)
        self._submit_span(s, notify="span.updated")

    def _on_warning(self, payload: dict, iteration: int, ev: Any) -> None:
        self._add_event("", "warning", str(payload.get("message") or "")[:2000], {"iteration": iteration})

    def _on_error(self, payload: dict, iteration: int, ev: Any) -> None:
        msg = str(payload.get("message") or "运行错误")
        self.trace["error"] = msg[:2000]
        self._add_event("", "error", msg[:2000], {"iteration": iteration})
        self._submit_trace()

    def _on_human_help_needed(self, payload: dict, iteration: int, ev: Any) -> None:
        s = self._new_span("human", "human_help.request", input_val={"reason": payload.get("reason")},
                           meta={"iteration": iteration, "confidence": payload.get("confidence")})
        self._close_span(s, output={"reason": payload.get("reason"),
                                    "confidence": payload.get("confidence"),
                                    "suggestion": payload.get("suggestion")})

    def _on_tool_deliver(self, payload: dict, iteration: int, ev: Any) -> None:
        # 可见终端交付是工具执行通道，挂到当前在途工具 Span 的事件流上
        target = self.open_tool_sids[-1] if self.open_tool_sids else ""
        self._add_event(target, "deliver", f"交付可见终端: {str(payload.get('command') or '')[:200]}")

    def _on_done(self, payload: dict, iteration: int, ev: Any) -> None:
        cost = payload.get("cost") or {}
        if isinstance(cost, dict):
            self._cost_snapshot.update(cost)
        if payload.get("state_history"):
            self._state_history = payload.get("state_history") or []
        final_state = str(payload.get("state") or "completed")
        self.finish(final_state, cost=self._cost_snapshot)

    # ── LLM 直插（由 runtime.llm_span 调用）──────────────────────────────

    def begin_llm_span(self, model: str, messages: list, tools: list,
                       ctx_meta: dict, parent_id: str | None = None) -> dict:
        inp = {"messages": messages, "tools": tools or [], "tools_count": len(tools or []),
               "temperature": ctx_meta.get("temperature"), "top_p": ctx_meta.get("top_p")}
        # 段偏移清单只随 input blob 外置存储（不占 inline span 行、不进模型 messages）
        if ctx_meta.get("system_prompt_manifest"):
            inp["system_prompt_manifest"] = ctx_meta["system_prompt_manifest"]
        s = self._new_span("llm", f"llm.{model or 'chat'}", input_val=inp,
                           parent_id=parent_id, model=model, meta={
                               "iteration": ctx_meta.get("iteration", 0),
                               "reasoning_budget": ctx_meta.get("reasoning_budget"),
                               "tool_names_count": len(tools or []),
                           })
        self._last_llm_sid = s["span_id"]
        self._submit_span(s, notify="span.started")
        return s

    def update_llm_span_input(self, s: dict, messages: list,
                              compression_applied: bool = True) -> None:
        """压缩重试重建 messages 后同步回写 LLM Span 输入，避免输入与输出错配。"""
        with self._lock:
            if s.get("status") != "running":
                return
            inp = dict(s.get("input") or {}) if isinstance(s.get("input"), dict) else {}
            inp["messages"] = redact_value(messages, max_items=2000)
            s["input"] = inp
            s["input_preview"] = preview_of(inp, 140)
            if compression_applied:
                s["meta"]["compression_applied"] = True
            s.pop("_input_prep", None)
            self._submit_span(s, notify="span.updated")

    def end_llm_span(self, s: dict, out: Any = None, error: str = "",
                     cancelled: bool = False, extra_cost: float | None = None) -> None:
        with self._lock:
            if out is not None:
                content = str(getattr(out, "content", "") or "")
                reasoning = str(getattr(out, "reasoning", "") or "")
                raw_tcs = getattr(out, "tool_calls", None) or []
                tcs = []
                for tc in raw_tcs:
                    if isinstance(tc, dict):
                        tcs.append({"id": tc.get("id") or "", "name": tc.get("name", ""),
                                    "arguments": tc.get("args", tc.get("arguments", {}))})
                    else:
                        tcs.append({"id": getattr(tc, "id", "") or "",
                                    "name": getattr(tc, "name", ""),
                                    "arguments": getattr(tc, "args", {})})
                s["tokens_in"] = int(getattr(out, "prompt_tokens", 0) or 0)
                s["tokens_out"] = int(getattr(out, "completion_tokens", 0) or 0)
                s["tokens_reasoning"] = int(getattr(out, "reasoning_tokens", 0) or 0)
                # TTFT / 缓存命中：仅在实测到时落 meta（缺失保持缺省，前端显示「—」）
                ttft = int(getattr(out, "ttft_ms", 0) or 0)
                if ttft > 0:
                    s["meta"]["ttft_ms"] = ttft
                cache = int(getattr(out, "cache_tokens", 0) or 0)
                if cache > 0:
                    s["meta"]["cache_tokens"] = cache
                s["meta"]["tool_calls_count"] = len(tcs)
                s["meta"]["finish"] = "tool_calls" if tcs else "stop"
                self._close_span(s, output={"content": content, "tool_calls": tcs},
                                 status="success")
                # 推理过程独立成子 Span（与原型一致：LLM 节点下挂思考子节点，不重复塞两份大文本）
                if reasoning:
                    t = self._new_span("thought", f"reasoning.{model_short(s['model'])}",
                                       input_val=None, parent_id=s["span_id"],
                                       start_ms=s["start_ms"], model=s["model"],
                                       meta={"iteration": s["meta"].get("iteration", 0), "chars": len(reasoning)})
                    self._close_span(t, output=reasoning, duration_ms=max(1, int(s["duration_ms"] * 0.6)),
                                     end_ms=s["start_ms"] + max(1, int(s["duration_ms"] * 0.6)))
            else:
                # 取消也归入终态映射：Span status 词表为 success/failed/interrupted
                self._close_span(s, output=None,
                                 status="interrupted" if cancelled else "failed",
                                 error=error or ("cancelled" if cancelled else "LLM 调用失败"))
            if extra_cost is not None:
                s["cost_usd"] = float(extra_cost)
                self._submit_span(s)
            self._recompute_stats()
            self._submit_trace()

    # ── 收尾与统计 ────────────────────────────────────────────────────────

    def _recompute_stats(self) -> None:
        all_s = list(self.spans.values())
        self.trace["span_count"] = len(all_s)
        self.trace["tool_count"] = sum(1 for s in all_s if s["span_type"] == "tool")
        self.trace["tool_fail_count"] = sum(1 for s in all_s if s["span_type"] == "tool" and s["status"] == "failed")
        self.trace["llm_count"] = sum(1 for s in all_s if s["span_type"] == "llm")
        tin = sum(int(s.get("tokens_in") or 0) for s in all_s)
        tout = sum(int(s.get("tokens_out") or 0) for s in all_s)
        if tin or tout:
            self.trace["tokens_in"] = tin
            self.trace["tokens_out"] = tout
        else:
            cs = self._cost_snapshot
            self.trace["tokens_in"] = int(cs.get("prompt_tokens") or 0)
            self.trace["tokens_out"] = int(cs.get("completion_tokens") or 0)
        self.trace["tokens_reasoning"] = sum(int(s.get("tokens_reasoning") or 0) for s in all_s)
        span_cost = round(sum(float(s.get("cost_usd") or 0.0) for s in all_s), 6)
        cs_cost = float(self._cost_snapshot.get("cost_usd") or 0.0)
        self.trace["cost_usd"] = span_cost if span_cost > 0 else cs_cost

    def finish(self, final_state: str, cost: dict | None = None,
               interrupted: bool = False, final_output: str = "") -> dict:
        with self._lock:
            if self._closed:
                return dict(self.trace)
            if cost:
                self._cost_snapshot.update(cost)
            # 先冲掉残余推理缓冲
            self._flush_reasoning()
            if self._plan_sid and self._plan_sid in self.spans:
                ps = self.spans[self._plan_sid]
                if ps.get("status") == "running":
                    ps["end_ms"] = now_ms()
                    ps["duration_ms"] = max(0, ps["end_ms"] - ps["start_ms"])
                    ps["status"] = "success"
                    self._submit_span(ps)

            # 未闭合的工具与人工 Span：标 interrupted，保留 legacy tool_calls 行 NULL 三态
            unclosed_tool_sids = []
            for sid, s in list(self.spans.items()):
                if s.get("status") == "running":
                    if s.get("span_type") == "tool":
                        unclosed_tool_sids.append(sid)
                    self._close_span(s, output=s.get("output"), status="interrupted",
                                     error=s.get("error") or "运行结束未收到结果回写",
                                     notify="span.finished")
            if unclosed_tool_sids:
                self.collector.submit_compat({"op": "forget", "span_ids": unclosed_tool_sids})
            self.open_tool_sids = []
            self.open_human_sids = []

            mapped = _TERMINAL_FROM_STATE.get(final_state, "success")
            if interrupted and mapped in ("running", "success"):
                mapped = "interrupted"
            self.trace["status"] = mapped
            self.trace["end_ms"] = now_ms()
            self.trace["duration_ms"] = max(0, self.trace["end_ms"] - self.trace["start_ms"])
            if cost and cost.get("cost_usd"):
                self._cost_snapshot["cost_usd"] = float(cost["cost_usd"])
            self._recompute_stats()

            final_text = final_output or "".join(self._content_tail).strip()
            self.trace["final_output"] = final_text[:65536]
            if mapped == "waiting_confirmation":
                self._add_event("", "state", "run 进入挂起等待（waiting_confirmation）")
            else:
                self._add_event("", "done", f"运行结束：{mapped}",
                                {"final_state": final_state, "state_history": self._state_history[-40:]})
            self._submit_trace()
            # run 结束立即同步落盘，保证终态与 Span 树对 REST 立即可见且崩溃不丢
            try:
                self.collector.flush_sync()
            except Exception as e:
                logger.warning("run 结束时轨迹同步刷盘失败（后台队列仍会重试新批次）: %s", e)
            self._closed = True
            return dict(self.trace)


def model_short(model: str) -> str:
    m = (model or "llm").split("/")[-1]
    return m[:32]


async def run_llm_span_async(handle: "LLMSpanHandle", coro):
    """包装一次 async LLM 调用（供装饰器/包装器场景复用）。"""
    try:
        res = await coro
        handle.complete(res)
        return res
    except asyncio.CancelledError as e:
        handle.fail(e, cancelled=True)
        raise
    except Exception as e:
        handle.fail(e)
        raise


class LLMSpanHandle:
    """上下文管理器：配合 ContextVar 栈传播父子 Span 关系。"""

    def __init__(self, session: TraceRunSession | None, model: str, messages: list,
                 tools: list, ctx_meta: dict) -> None:
        self.session = session
        self.model = model
        self.messages = messages
        self.tools = tools
        self.ctx_meta = ctx_meta
        self.span: dict | None = None
        self.token = None
        self._t0 = 0.0

    def __enter__(self) -> "LLMSpanHandle":
        from . import runtime

        self._t0 = time.perf_counter()
        if self.session is not None and not self.session._closed:
            parent_id = runtime.current_span_id()
            self.span = self.session.begin_llm_span(
                self.model, self.messages, self.tools, self.ctx_meta, parent_id=parent_id,
            )
            if self.span is not None:
                self.token = runtime.push_span(self.span["span_id"])
        return self

    def _price_cost(self, tin: int, tout: int) -> float | None:
        try:
            from agent.cost_tracker import calc_cost
            return float(calc_cost(tin, tout, self.model))
        except Exception:
            # cost_tracker 不可用时用 get_model_pricing 手算；再失败返回 None 不影响轨迹
            try:
                from agent.cost_tracker import get_model_pricing
                ip, op = get_model_pricing(self.model)
                return round((tin / 1_000_000) * ip + (tout / 1_000_000) * op, 6)
            except Exception as e:
                logger.debug("LLM Span 成本估算跳过: %s", e)
                return None

    def complete(self, out: Any) -> None:
        if self.session is None or self.span is None:
            return
        wall_ms = int((time.perf_counter() - self._t0) * 1000)
        tin = int(getattr(out, "prompt_tokens", 0) or 0)
        tout = int(getattr(out, "completion_tokens", 0) or 0)
        cost = self._price_cost(tin, tout)
        self.session.end_llm_span(self.span, out=out, extra_cost=cost)
        if wall_ms > self.span.get("duration_ms", 0):
            self.span["duration_ms"] = wall_ms
            self.span["end_ms"] = self.span["start_ms"] + wall_ms
            self.session._recompute_stats()
            self.session.collector.submit_span(self.span)

    def replace_input_messages(self, messages: list, compression_applied: bool = True) -> None:
        if self.session is not None and self.span is not None:
            self.session.update_llm_span_input(self.span, messages, compression_applied)

    def fail(self, exc: BaseException, cancelled: bool = False) -> None:
        if self.session is None or self.span is None:
            return
        is_cancel = cancelled or isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt))
        self.session.end_llm_span(self.span, out=None, error=str(exc), cancelled=is_cancel)

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        try:
            from . import runtime
            if self.token is not None:
                runtime.pop_span(self.token)
                self.token = None
        except Exception as e:
            logger.debug("ContextVar Span 栈恢复失败: %s", e)
        if exc_type is not None:
            self.fail(exc_val or RuntimeError(str(exc_type)),
                      cancelled=(exc_type is asyncio.CancelledError))
        return False
