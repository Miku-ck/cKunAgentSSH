"""助手 / 工具跨 Span 溯源核对（message_links + stream 投影集成）。"""
from __future__ import annotations

from agent_trace.message_links import build_assistant_link, build_tool_link
from agent_trace.stream import project_trace_stream


def _llm(sid: str, seq: int, msgs: list[dict], out: dict | None, meta: dict | None = None) -> dict:
    return {
        "span_id": sid, "span_type": "llm", "seq": seq, "start_ms": seq * 1000,
        "end_ms": seq * 1000 + 500, "parent_id": None, "status": "success",
        "input": {"messages": msgs}, "output": out, "meta": meta or {"finish": "stop"},
    }


def _tool(sid: str, seq: int, tc_id: str, args: dict, out, meta: dict | None = None) -> dict:
    m = {"tool_call_id": tc_id, "iteration": 1}
    m.update(meta or {})
    return {
        "span_id": sid, "span_type": "tool", "seq": seq, "start_ms": seq * 1000,
        "end_ms": seq * 1000 + 200, "parent_id": None, "status": "success",
        "input": args, "output": out, "meta": m,
    }


def test_assistant_link_exact_and_trimmed_and_not_found():
    tcs = [{"id": "c1", "name": "ssh_exec", "arguments": {"cmd": "ls"}},
           {"id": "c2", "name": "ssh_exec", "arguments": {"cmd": "pwd"}}]
    lm1 = _llm("l1", 1, [{"role": "user", "content": "hi"}], {"content": "我先看下", "tool_calls": tcs},
               {"finish": "tool_calls"})
    # 驱动裁剪 max_tool_calls_per_turn：input 里只带 c1
    lm2 = _llm("l2", 5, [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "我先看下", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "ssh_exec", "arguments": '{"cmd":"ls"}'}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "file.txt"},
    ], {"content": "查完了", "tool_calls": []}, {"finish": "stop"})
    link = build_assistant_link(lm1, [lm2])
    assert link["tool_call_count"] == 2 and link["tool_names"] == ["ssh_exec", "ssh_exec"]
    assert link["finish"] == "tool_calls"
    assert link["input_check"]["status"] == "tool_calls_trimmed"
    assert link["input_check"]["msg_index"] == 1 and link["input_check"]["sent_tool_call_count"] == 1

    # 终态回复不进入任何后续 LLM input
    final_link = build_assistant_link(lm2, [])
    assert final_link["input_check"]["status"] == "not_found"
    assert final_link["input_check"]["msg_index"] is None


def test_tool_link_request_source_and_result_statuses():
    lm1 = _llm("l1", 1, [{"role": "user", "content": "ls"}], {
        "content": "", "tool_calls": [{"id": "tc-1", "name": "ssh_exec", "arguments": {"cmd": "ls"}}],
    }, {"finish": "tool_calls"})
    # Tool Span output 是全量 100 字；发给模型的 role=tool content 被截断成 40 字
    full_out = "x" * 100
    t1 = _tool("t1", 2, "tc-1", {"cmd": "ls"}, full_out)
    lm2 = _llm("l2", 3, [
        {"role": "user", "content": "ls"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "tc-1", "type": "function", "function": {"name": "ssh_exec", "arguments": '{"cmd":"ls"}'}},
        ]},
        {"role": "tool", "tool_call_id": "tc-1", "content": "x" * 40, "priority": "normal"},
    ], {"content": "看到了", "tool_calls": []})

    link = build_tool_link(t1, [lm1, t1, lm2])
    assert link["request_span_id"] == "l1" and link["request_tc_index"] == 0
    assert link["args_match"] is True
    assert link["result_status"] == "modified_in_input"
    assert link["result_msg"] == {
        "llm_span_id": "l2", "msg_index": 2, "content_chars": 40, "output_chars": 100,
    }

    # 最后一个工具之后无 LLM → 如实 no_later_llm
    t2 = _tool("t2", 4, "tc-2", {}, "ok")
    assert build_tool_link(t2, [lm1, t1, lm2, t2])["result_status"] == "no_later_llm"


def test_project_stream_attaches_links_and_tool_only_stream_too():
    sys_p = "你是助手"
    m1 = [{"role": "system", "content": sys_p}, {"role": "user", "content": "看下目录"}]
    l1 = _llm("l1", 1, m1, {
        "content": "我来执行 ls", "tool_calls": [{"id": "tc-1", "name": "ssh_exec", "arguments": {"cmd": "ls"}}],
    }, {"finish": "tool_calls"})
    t1 = _tool("t1", 2, "tc-1", {"cmd": "ls"}, "a.txt\nb.txt")
    m2 = m1 + [
        {"role": "assistant", "content": "我来执行 ls", "tool_calls": [
            {"id": "tc-1", "type": "function", "function": {"name": "ssh_exec", "arguments": '{"cmd": "ls"}'}},
        ]},
        {"role": "tool", "tool_call_id": "tc-1", "content": "a.txt\nb.txt", "priority": "normal"},
    ]
    l2 = _llm("l2", 3, m2, {"content": "目录里有 a.txt 和 b.txt", "tool_calls": []}, {"finish": "stop"})
    stream, _ = project_trace_stream([l1, t1, l2], task_goal="看下目录")

    a_rows = [r for r in stream if r["kind"] == "assistant"]
    assert len(a_rows) == 2
    assert a_rows[0]["asst_meta"]["input_check"]["status"] == "exact"
    assert a_rows[0]["asst_meta"]["input_check"]["msg_index"] == 2
    assert a_rows[1]["asst_meta"]["input_check"]["status"] == "not_found"

    t_rows = [r for r in stream if r["kind"] == "tool"]
    assert len(t_rows) == 1
    assert t_rows[0]["tool_meta"]["result_status"] == "verified_in_input"

    # 纯工具旧轨迹也带 tool_meta
    legacy, _ = project_trace_stream([_tool("t9", 1, "", {}, "legacy-out")])
    assert legacy[0]["kind"] == "tool" and legacy[0]["tool_meta"]["orphan_result"] is False
