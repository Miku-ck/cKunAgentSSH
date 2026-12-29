"""助手 / 工具消息行的跨 Span 溯源核对（纯函数，不依赖 DB / harness）。

原则：只按真实 Span output 与后续真实 LLM ``input.messages`` 比对，缺证据就返回未找到/未核对，
绝不构造替代 message 或猜测来源 Span。
"""
from __future__ import annotations

import json
from typing import Any


def _messages_of(span: dict) -> list[dict] | None:
    inp = span.get("input")
    if isinstance(inp, dict):
        msgs = inp.get("messages")
    elif isinstance(inp, list):
        msgs = inp
    else:
        return None
    if not isinstance(msgs, list):
        return None
    return [m for m in msgs if isinstance(m, dict)]


def _msg_text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, str):
        return c
    if c is None:
        return ""
    if isinstance(c, list):
        parts = [
            str(p.get("text", "")) for p in c
            if isinstance(p, dict) and p.get("type") in (None, "text")
        ]
        return "\n".join(p for p in parts if p)
    return str(c)


def _norm_args(args: Any) -> Any:
    if isinstance(args, str):
        try:
            return json.loads(args)
        except ValueError:
            return args
    return args


def _msg_tool_ids(m: dict) -> list[str]:
    tcs = m.get("tool_calls")
    if not isinstance(tcs, list):
        return []
    return [str(t.get("id") or "") for t in tcs if isinstance(t, dict)]


def build_assistant_link(lm: dict, later_llms: list[dict]) -> dict[str, Any]:
    """汇总本次助手输出的工具调用事实，并在后续 LLM input.messages 中核对 assistant 消息。

    input_check.status 取值：
    - exact：正文与 tool_calls id 序列均与后续 input 中某条 role=assistant 完全一致；
    - tool_calls_trimmed：正文一致，但 input 中 tool_calls 是原始序列的前缀子集
      （driver.py 的 max_tool_calls_per_turn 超限裁剪所致）；
    - content_only：正文一致，但 tool_calls 集合/顺序存在其它差异；
    - not_found：后续 LLM 输入中未找到正文匹配的 assistant 消息（终态回复或已被压缩改写）。
    """
    out = lm.get("output") if isinstance(lm.get("output"), dict) else {}
    raw_tcs = out.get("tool_calls") if isinstance(out.get("tool_calls"), list) else []
    tc_list = [t for t in raw_tcs if isinstance(t, dict)]
    tc_ids = [str(t.get("id") or "") for t in tc_list]
    tc_names = [str(t.get("name") or "") for t in tc_list]
    content = str(out.get("content") or "")

    best_trimmed: dict | None = None
    best_partial: dict | None = None
    for lm2 in later_llms:
        msgs = _messages_of(lm2)
        if msgs is None:
            continue
        for mi, m in enumerate(msgs):
            if m.get("role") != "assistant" or _msg_text(m) != content:
                continue
            m_ids = _msg_tool_ids(m)
            entry = {
                "llm_span_id": lm2.get("span_id"),
                "msg_index": mi,
                "sent_tool_call_count": len(m_ids),
            }
            if m_ids == tc_ids:
                return {
                    "tool_call_count": len(tc_list),
                    "tool_names": tc_names,
                    "finish": (lm.get("meta") or {}).get("finish") or None,
                    "input_check": {"status": "exact", **entry},
                }
            if len(m_ids) < len(tc_ids) and tc_ids[:len(m_ids)] == m_ids and best_trimmed is None:
                best_trimmed = {"status": "tool_calls_trimmed", **entry}
            elif best_partial is None:
                best_partial = {"status": "content_only", **entry}

    meta = lm.get("meta") if isinstance(lm.get("meta"), dict) else {}
    check = best_trimmed or best_partial or {
        "status": "not_found",
        "llm_span_id": None,
        "msg_index": None,
        "sent_tool_call_count": None,
    }
    return {
        "tool_call_count": len(tc_list),
        "tool_names": tc_names,
        "finish": meta.get("finish") or None,
        "input_check": check,
    }


def build_tool_link(tool_span: dict, ordered: list[dict]) -> dict[str, Any]:
    """核对工具调用的请求来源（LLM output.tool_calls）与模型实际收到的 role=tool 结果消息。

    result_status 取值：
    - verified_in_input：在后续 LLM input.messages 中找到该 tool_call_id 的 role=tool 消息，
      且 content 与 Tool Span output 逐字一致；
    - modified_in_input：找到了对应 role=tool 消息，但 content 与 Tool Span output 不同
      （头尾截断 / 上下文压缩 / 陈旧归档 / 安全点提示追加等）；
    - no_later_llm：该工具之后没有新的 LLM 调用，结果未再发给模型；
    - not_found_in_later_llm：之后有 LLM 调用，但输入里未找到该 tool_call_id 的 role=tool 消息
      （例如历史已被压缩移除）。
    """
    meta = tool_span.get("meta") if isinstance(tool_span.get("meta"), dict) else {}
    tc_id = str(meta.get("tool_call_id") or "")
    seq = tool_span.get("seq", 0)
    t_input = tool_span.get("input")

    req_span_id = None
    req_tc_index = None
    req_name = None
    args_match: bool | None = None
    if tc_id:
        for lm in ordered:
            if lm.get("span_type") != "llm":
                continue
            out = lm.get("output")
            tcs = out.get("tool_calls") if isinstance(out, dict) and isinstance(out.get("tool_calls"), list) else []
            for ti, t in enumerate(tcs):
                if isinstance(t, dict) and str(t.get("id") or "") == tc_id:
                    req_span_id = lm.get("span_id")
                    req_tc_index = ti
                    req_name = str(t.get("name") or "")
                    if t_input is not None:
                        args_match = _norm_args(t.get("arguments")) == _norm_args(t_input)
                    break
            if req_span_id is not None:
                break

    later_llms = [s for s in ordered if s.get("span_type") == "llm" and s.get("seq", 0) > seq]
    raw_out = tool_span.get("output")
    raw_str = (
        raw_out if isinstance(raw_out, str)
        else ("" if raw_out is None else json.dumps(raw_out, ensure_ascii=False, default=str))
    )
    result_status = "no_later_llm"
    result_msg: dict | None = None
    if later_llms and tc_id:
        result_status = "not_found_in_later_llm"
        for lm2 in later_llms:
            msgs = _messages_of(lm2)
            if msgs is None:
                continue
            for mi, m in enumerate(msgs):
                if m.get("role") == "tool" and str(m.get("tool_call_id") or "") == tc_id:
                    text = _msg_text(m)
                    result_status = "verified_in_input" if text == raw_str else "modified_in_input"
                    result_msg = {
                        "llm_span_id": lm2.get("span_id"),
                        "msg_index": mi,
                        "content_chars": len(text),
                        "output_chars": len(raw_str),
                    }
                    break
            if result_msg is not None:
                break

    return {
        "tool_call_id": tc_id,
        "request_span_id": req_span_id,
        "request_tc_index": req_tc_index,
        "request_name": req_name,
        "args_match": args_match,
        "orphan_result": bool(meta.get("orphan_result")),
        "skipped": bool(meta.get("skipped")),
        "skip_reason": str(meta.get("skip_reason") or ""),
        "result_status": result_status,
        "result_msg": result_msg,
    }
