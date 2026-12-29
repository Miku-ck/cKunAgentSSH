"""用户消息流行投影：精确 msg_index 与 role=user 策略注入防冒充测试。"""
from __future__ import annotations

from agent_trace.stream import _is_user_injection, project_trace_stream


def _llm_span(sid: str, seq: int, msgs: list) -> dict:
    return {
        "span_id": sid, "trace_id": "t1", "parent_id": None, "seq": seq,
        "span_type": "llm", "name": "llm.m", "status": "success",
        "start_ms": 1000 + seq * 10, "end_ms": 1100 + seq * 10, "duration_ms": 100,
        "model": "m", "input": {"messages": msgs, "tools": []},
        "output": {"content": "ok", "tool_calls": []},
        "meta": {"iteration": seq - 1},
    }


def test_user_msg_index_points_to_raw_input_messages_position():
    goal = "杭州西湖介绍"
    sys_msg = {"role": "system", "content": "你是助手"}
    hist_u = {"role": "user", "content": "今天杭州天气"}
    hist_a = {"role": "assistant", "content": "晴"}
    cur_u = {"role": "user", "content": goal}
    guide = {"role": "user", "content": "[意图引导] 思考预算：低"}
    raw = [sys_msg, "非字典占位项", hist_u, hist_a, cur_u, guide]
    # 首轮非 dict 项被内部过滤后，cur_u 的原始数组下标仍是 4 而不是 3
    spans = [_llm_span("sp1", 1, raw)]
    stream, _ = project_trace_stream(spans, task_goal=goal)
    users = [it for it in stream if it["kind"] == "user"]
    assert len(users) == 1
    assert users[0]["text"] == goal
    idx = users[0]["msg_index"]
    assert idx == 4
    assert raw[idx]["content"] == goal


def test_policy_injections_with_changing_text_never_become_user_rows():
    goal = "巡检服务器"
    base_sys = {"role": "system", "content": "基础提示"}
    u1 = {"role": "user", "content": goal}
    a1 = {"role": "assistant", "content": "先查看负载", "tool_calls": [{"id": "c1"}]}
    t1 = {"role": "tool", "tool_call_id": "c1", "content": "load 1.0"}
    round1 = [
        base_sys, u1,
        {"role": "user", "content": "[意图引导] 思考预算：标准"},
        {"role": "user", "content": "[渐进收集] 批量读取第 1 批"},
        {"role": "user", "content": "[工具调用纪律] 每轮最多 4 个"},
        {"role": "user", "content": "[目标验收] 你已经停止调用工具\n目标A"},
        {"role": "user", "content": "[用户澄清结果]\n用户选择跳过"},
        {"role": "user", "content": "[系统] 运行已从持久安全点恢复。请先重新规划"},
        {"role": "user", "content": "工具 ssh_exec 调用意图不明：参数缺失\n已发送问题给用户"},
        {"role": "user", "content": "一个澄清问题正在等待用户回答，请不要重试调用同一工具。"},
    ]
    # 第二轮这些注入文案全部发生变化：若不识别为注入，会被多重集增量误判为新用户发言
    round2 = [m for m in round1 if m is not None] + [
        a1, t1,
        {"role": "user", "content": "[意图引导] 思考预算：极高"},
        {"role": "user", "content": "[渐进收集] 批量读取第 2 批"},
        {"role": "user", "content": "[工具调用纪律] 每轮最多 2 个"},
        {"role": "user", "content": "[目标验收] 你已经停止调用工具\n目标B"},
    ]
    stream, _ = project_trace_stream(
        [_llm_span("sp1", 1, round1), _llm_span("sp2", 2, round2)], task_goal=goal,
    )
    users = [it for it in stream if it["kind"] == "user"]
    assert [u["text"] for u in users] == [goal]

    ctx_why = {it.get("why") for it in stream if it["kind"] == "context"}
    assert "意图引导" in ctx_why
    assert "渐进收集" in ctx_why
    assert "工具调用纪律" in ctx_why
    assert "目标验收" in ctx_why
    assert "用户澄清结果" in ctx_why
    assert "断点恢复" in ctx_why
    assert all(" · 上下文" not in w for w in ctx_why if w)


def test_real_user_followup_increment_and_repeat_still_emitted():
    goal = "第一步"
    round1 = [{"role": "system", "content": "sys"}, {"role": "user", "content": goal}]
    # 后续输入里出现两条新真实用户消息（一条与历史同文「继续」，一条新指令）
    u_cont1 = {"role": "user", "content": "继续"}
    round2 = round1 + [{"role": "assistant", "content": "第一步已完成"}, u_cont1]
    round3 = round2 + [
        {"role": "assistant", "content": "第二步已完成"},
        {"role": "user", "content": "继续"},
    ]
    stream, _ = project_trace_stream(
        [_llm_span("sp1", 1, round1), _llm_span("sp2", 2, round2), _llm_span("sp3", 3, round3)],
        task_goal=goal,
    )
    users = [it for it in stream if it["kind"] == "user"]
    assert [(u["iter"], u["text"]) for u in users] == [(1, "第一步"), (2, "继续"), (3, "继续")]
    for u in users:
        assert u["msg_index"] >= 0


def test_user_injection_exact_prefix_avoids_overbroad_system_match():
    # 精确匹配断点恢复整句前缀，普通以「[系统]」开头的真实输入不会被泛化误吞
    assert _is_user_injection("[系统] 运行已从持久安全点恢复。请先…") is True
    assert _is_user_injection("[系统] 这是我手工写的排查笔记") is False


def test_context_card_kind_dedup_role_and_origin_derivation():
    sys_content = (
        "你是助手\n\n[系统时间] 当前时间：2026\n\n[目标机环境] Ubuntu\n\n"
        "[系统策略提醒] 历史遗留前缀（后端无此注入模板）"
    )
    msgs = [
        {"role": "system", "content": sys_content},
        {"role": "user", "content": "你好"},
        {"role": "user", "content": "[意图引导] 思考预算：低"},
        {"role": "user", "content": "工具 ssh_exec 调用意图不明：缺少主机"},
    ]
    stream, ctx_deltas = project_trace_stream([_llm_span("sp1", 1, msgs)], task_goal="你好")
    rows = [it for it in stream if it["kind"] == "context" and it["why"] != "初始化系统提示词"]
    assert len(rows) == 5  # 3 个 system 括号段 + 2 条 role=user 注入
    by_why = {r["why"]: r for r in rows}

    time_row = by_why["系统时间"]
    assert time_row["origin"] == "prompt_time" and "prompt_builder.py" in time_row["origin_label"]

    guide_row = by_why["意图引导"]
    assert guide_row["origin"] == "driver_intent" and "driver.py" in guide_row["origin_label"]

    # 「工具 xxx 调用意图不明」非「工具 」泛匹配，必须精确归入澄清流程
    clarify_row = by_why["策略注入 · role=user"]
    assert clarify_row["origin"] == "clarify_flow" and "clarification.py" in clarify_row["origin_label"]

    # 后端业务源码中没有注入模板的历史前缀：如实标未定位，绝不编造模块名
    legacy_row = by_why["策略提醒 · 注入"]
    assert legacy_row["origin"] == "unidentified_sys_seg"
    assert "未匹配" in legacy_row["origin_label"]

    # 卡片 kind 去重（不再出现「上下文增量 · 系统时间 · 上下文」），并携带真实 role 供来源说明
    cards = ctx_deltas["sp1"]["items"]
    for r in rows:
        card = cards[r["ctx_id"]]
        assert " · 上下文" not in card["kind"] or card["kind"].count("上下文") <= 1
        assert card["kind"] not in ("上下文策略注入（role=user）",)
        expected_role = "system" if r["why"] not in ("意图引导", "策略注入 · role=user") else "user"
        assert card["role"] == expected_role
    assert cards[time_row["ctx_id"]]["kind"] == "系统时间"
