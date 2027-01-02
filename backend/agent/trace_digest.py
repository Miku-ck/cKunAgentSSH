"""轨迹摘要（TraceDigest）— 轨迹反思与即时反思共享的可核验证据输入。

单一事实源：优先读 Trace v2 存储（service.get_trace_bundle，历史 run 自动走
legacy 投影），不重新采集 run 现场；所有来自工具输出 / 命令回显 / 模型答复的
文本均经 prompt_safety 清洗后再进入摘要，避免不可信内容借反思结果回流成提示
注入。每个证据片段携带 span_id，供 L2 反思引用并在服务端校验（防编造证据）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from agent.prompt_safety import clean_memory_item

_PREVIEW_LIMIT = 180
_ERROR_LIMIT = 200
_FINAL_OUTPUT_LIMIT = 800
_DIGEST_TEXT_MAX = 6000
_MAX_FAILED_SPANS = 12
_MAX_TOOL_SEQ = 30
_MAX_ERRORS = 8
_MAX_SPAN_IDS = 200


def _clean(text: Any, limit: int) -> str:
    cleaned = clean_memory_item(str(text or ""))
    if len(cleaned) > limit:
        return cleaned[:limit] + "…"
    return cleaned


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass
class DigestSpan:
    """摘要中的单个证据 Span（文本已清洗并截断）。"""
    span_id: str
    span_type: str
    name: str
    status: str
    duration_ms: int = 0
    iteration: Optional[int] = None
    input_preview: str = ""
    output_preview: str = ""
    error: str = ""
    in_loop: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "span_type": self.span_type,
            "name": self.name,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "iteration": self.iteration,
            "input_preview": self.input_preview,
            "output_preview": self.output_preview,
            "error": self.error,
            "in_loop": self.in_loop,
        }


@dataclass
class TraceDigest:
    """一次 run 的可核验摘要：指标 + 证据 Span + 循环告警 + 最终答复。"""
    trace_id: str
    goal: str
    status: str
    model: str = ""
    duration_ms: int = 0
    iterations: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_reasoning: int = 0
    cost_usd: float = 0.0
    span_counts: dict[str, int] = field(default_factory=dict)
    tool_count: int = 0
    tool_fail_count: int = 0
    llm_count: int = 0
    failed_spans: list[DigestSpan] = field(default_factory=list)
    key_spans: list[DigestSpan] = field(default_factory=list)
    tool_sequence: list[str] = field(default_factory=list)
    loop_alert: Optional[dict[str, Any]] = None
    errors: list[str] = field(default_factory=list)
    final_output: str = ""
    span_ids: list[str] = field(default_factory=list)

    @property
    def evidence_span_ids(self) -> list[str]:
        """可被反思引用的合法 span_id 集合（保序去重）。"""
        seen: set[str] = set()
        out: list[str] = []
        for sid in self.span_ids:
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
        return out

    def has_span(self, span_id: str) -> bool:
        return bool(span_id) and span_id in set(self.span_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "goal": self.goal,
            "status": self.status,
            "model": self.model,
            "duration_ms": self.duration_ms,
            "iterations": self.iterations,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "tokens_reasoning": self.tokens_reasoning,
            "cost_usd": self.cost_usd,
            "span_counts": dict(self.span_counts),
            "tool_count": self.tool_count,
            "tool_fail_count": self.tool_fail_count,
            "llm_count": self.llm_count,
            "failed_spans": [s.to_dict() for s in self.failed_spans],
            "key_spans": [s.to_dict() for s in self.key_spans],
            "tool_sequence": list(self.tool_sequence),
            "loop_alert": self.loop_alert,
            "errors": list(self.errors),
            "final_output": self.final_output,
            "span_ids": self.evidence_span_ids,
        }

    def to_text(self, max_chars: int = _DIGEST_TEXT_MAX) -> str:
        """渲染为带证据 id 的紧凑文本（供 L2 反思 prompt 使用）。"""
        parts: list[str] = [
            f"[任务]\n{_clean(self.goal, 500) or '（空）'}",
            (
                "[结果]\n"
                f"状态={self.status}；模型={self.model or '未知'}；轮次={self.iterations}；"
                f"耗时={self.duration_ms}ms；工具调用={self.tool_count}"
                f"（失败 {self.tool_fail_count}）；LLM 调用={self.llm_count}；"
                f"token={self.tokens_in}/{self.tokens_out}/{self.tokens_reasoning}；"
                f"成本=${self.cost_usd:.4f}"
            ),
        ]
        if self.tool_sequence:
            seq = " → ".join(self.tool_sequence[:_MAX_TOOL_SEQ])
            parts.append(f"[工具调用序列]\n{seq}")
        if self.failed_spans:
            lines = []
            for s in self.failed_spans[:_MAX_FAILED_SPANS]:
                detail = s.error or s.output_preview or s.input_preview
                lines.append(
                    f"- [{s.span_id}] {s.span_type}/{s.name} status={s.status}"
                    + (f" iter={s.iteration}" if s.iteration is not None else "")
                    + (f"：{detail}" if detail else "")
                )
            parts.append("[失败与异常证据]\n" + "\n".join(lines))
        if self.loop_alert:
            alert = self.loop_alert
            ids = ",".join(str(x) for x in (alert.get("span_ids") or [])[:8])
            parts.append(
                f"[循环告警]\n{_clean(alert.get('text'), 200)}（span_ids: {ids}）"
            )
        if self.errors:
            parts.append("[错误]\n" + "\n".join(self.errors[:_MAX_ERRORS]))
        if self.final_output:
            parts.append(f"[最终答复]\n{_clean(self.final_output, _FINAL_OUTPUT_LIMIT)}")
        text = "\n\n".join(parts)
        if len(text) > max_chars:
            return text[: max_chars - 1] + "…"
        return text


def _span_iteration(span: dict[str, Any]) -> Optional[int]:
    meta = span.get("meta")
    if isinstance(meta, dict):
        it = meta.get("iteration")
        if isinstance(it, int) and not isinstance(it, bool):
            return it
    return None


def _digest_span(span: dict[str, Any], loop_ids: set[str]) -> DigestSpan:
    sid = str(span.get("span_id") or "")
    return DigestSpan(
        span_id=sid,
        span_type=str(span.get("span_type") or ""),
        name=str(span.get("name") or ""),
        status=str(span.get("status") or ""),
        duration_ms=_as_int(span.get("duration_ms")),
        iteration=_span_iteration(span),
        input_preview=_clean(span.get("input_preview"), _PREVIEW_LIMIT),
        output_preview=_clean(span.get("output_preview"), _PREVIEW_LIMIT),
        error=_clean(span.get("error"), _ERROR_LIMIT),
        in_loop=sid in loop_ids,
    )


def _digest_from_spans(
    trace_id: str,
    trace: dict[str, Any],
    spans: list[dict[str, Any]],
    loop_alert: Optional[dict[str, Any]],
    errors: list[str],
) -> TraceDigest:
    ordered = sorted(spans, key=lambda s: (_as_int(s.get("seq")), str(s.get("span_id") or "")))
    loop_ids = {str(x) for x in ((loop_alert or {}).get("span_ids") or [])}
    counts: dict[str, int] = {}
    for s in ordered:
        st = str(s.get("span_type") or "unknown")
        counts[st] = counts.get(st, 0) + 1
    tool_spans = [s for s in ordered if s.get("span_type") == "tool"]
    llm_spans = [s for s in ordered if s.get("span_type") == "llm"]
    failed = [
        _digest_span(s, loop_ids)
        for s in ordered
        if str(s.get("status") or "") in ("failed", "interrupted")
        or bool(s.get("error"))
    ]
    key_spans = [_digest_span(s, loop_ids) for s in ordered[:_MAX_SPAN_IDS]]
    max_iter = -1
    for s in ordered:
        it = _span_iteration(s)
        if it is not None and it > max_iter:
            max_iter = it
    iterations = max_iter + 1 if max_iter >= 0 else len(llm_spans)
    tool_fail = sum(1 for s in tool_spans if str(s.get("status") or "") == "failed")
    if not tool_fail:
        tool_fail = _as_int(trace.get("tool_fail_count"))
    final_output = str(trace.get("final_output") or "")
    if not final_output:
        for s in reversed(llm_spans):
            out = str(s.get("output_preview") or "")
            if out:
                final_output = out
                break
    return TraceDigest(
        trace_id=trace_id,
        goal=_clean(trace.get("goal"), 500),
        status=str(trace.get("status") or ""),
        model=_clean(trace.get("model"), 120),
        duration_ms=_as_int(trace.get("duration_ms")),
        iterations=iterations,
        tokens_in=_as_int(trace.get("tokens_in")),
        tokens_out=_as_int(trace.get("tokens_out")),
        tokens_reasoning=_as_int(trace.get("tokens_reasoning")),
        cost_usd=_as_float(trace.get("cost_usd")),
        span_counts=counts,
        tool_count=len(tool_spans) or _as_int(trace.get("tool_count")),
        tool_fail_count=tool_fail,
        llm_count=len(llm_spans) or _as_int(trace.get("llm_count")),
        failed_spans=failed[:_MAX_FAILED_SPANS],
        key_spans=key_spans,
        tool_sequence=[str(s.get("name") or "?") for s in tool_spans[:_MAX_TOOL_SEQ]],
        loop_alert=loop_alert,
        errors=[_clean(e, _ERROR_LIMIT) for e in errors[:_MAX_ERRORS] if str(e or "").strip()],
        final_output=_clean(final_output, _FINAL_OUTPUT_LIMIT),
        span_ids=[str(s.get("span_id") or "") for s in ordered[:_MAX_SPAN_IDS]],
    )


def build_trace_digest(trace_id: str) -> Optional[TraceDigest]:
    """从 Trace v2 存储（含历史 run 的 legacy 投影）构建摘要；不存在返回 None。"""
    if not trace_id:
        return None
    from agent_trace.service import get_trace_bundle

    bundle = get_trace_bundle(trace_id, resolve_all=False)
    if not bundle:
        return None
    trace = bundle.get("trace") or {}
    spans = bundle.get("spans") or []
    errors: list[str] = []
    if trace.get("error"):
        errors.append(str(trace.get("error")))
    for s in sorted(spans, key=lambda x: _as_int(x.get("seq"))):
        err = str(s.get("error") or "")
        if err and err not in errors:
            errors.append(err)
    return _digest_from_spans(
        trace_id, trace, spans, bundle.get("loop_alert"), errors,
    )


def build_trace_digest_from_run(
    *,
    run_id: str,
    task: str,
    final_state: str,
    iterations: int = 0,
    tool_calls: Optional[list[dict[str, Any]]] = None,
    final_content: str = "",
    cost_usd: float = 0.0,
    total_tokens: int = 0,
    errors: Optional[list[str]] = None,
) -> TraceDigest:
    """从路由层已采集的 RunTrace 现场构建摘要（trace store 无数据时兜底）。"""
    spans: list[dict[str, Any]] = []
    for idx, tc in enumerate(tool_calls or []):
        succ = tc.get("success")
        status = "success" if succ else ("failed" if succ is False else "interrupted")
        args = tc.get("args")
        result = tc.get("result")
        spans.append({
            "span_id": f"legacy_tc_{tc.get('id', idx)}",
            "seq": idx + 1,
            "span_type": "tool",
            "name": str(tc.get("tool") or "tool"),
            "status": status,
            "duration_ms": _as_int(tc.get("duration_ms")),
            "input_preview": str(args),
            "output_preview": str(result or tc.get("output") or ""),
            "error": str(tc.get("error") or "") if status != "success" else "",
            "meta": {"iteration": tc.get("iteration")},
        })
    trace = {
        "goal": task,
        "status": final_state,
        "duration_ms": 0,
        "tokens_in": 0,
        "tokens_out": total_tokens,
        "tokens_reasoning": 0,
        "cost_usd": cost_usd,
        "tool_count": len(spans),
        "tool_fail_count": sum(1 for s in spans if s["status"] == "failed"),
        "llm_count": _as_int(iterations),
        "final_output": final_content,
    }
    return _digest_from_spans(run_id, trace, spans, None, list(errors or []))


__all__ = [
    "DigestSpan",
    "TraceDigest",
    "build_trace_digest",
    "build_trace_digest_from_run",
]
