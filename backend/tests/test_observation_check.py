"""观测校验钩子（P1）回归：远端退出码分流 / 有界局部修正 / 耗尽后升级去重。

钉住的行为：
1. 远端已执行但退出码非 0（含 [exit_code=N] 哨兵）不算参数错：不计入参数错熔断，
   反馈按退出码/stderr 说真话，并给第 1/2、2/2 次局部修正提示；
2. 局部修正耗尽 → 置 observation_escalation，经既有 should_reroute 升级；
   连败阈值已触发时不重复追加原因，不重复累加切换次数；
3. 工具成功后清掉该工具的修正计数与挂起升级标记；
4. 策略拦截/远端未取得退出码/参数非法各自口径正确（不新增事件类型，只改正文）。
"""
from __future__ import annotations

from agent.harness.contracts import ErrorType, RunContext, ToolResult
from agent.harness.observation_check import (
    MAX_LOCAL_CORRECTIONS,
    META_ESCALATION,
    consume_observation_escalation,
)
from agent.harness.stirrups import build_tool_result_text
from agent.intent_router import (
    ExecutionStrategy,
    RouteDecision,
    maybe_runtime_reroute,
    should_reroute,
)


def _remote_fail(rc: int = 2, stderr: str = "grep: /nope: No such file") -> ToolResult:
    out = f"no match\n[stderr]\n{stderr}\n[exit_code={rc}]"
    return ToolResult(False, out, f"exit_code={rc}")


def _route(strategy=ExecutionStrategy.REACT_DIRECT) -> RouteDecision:
    return RouteDecision(
        strategy=strategy, confidence=0.8, reason_codes=["init"],
        estimated_steps=3, host_count=1, is_change=False,
    )


def test_remote_nonzero_exit_not_counted_as_arg_error():
    ctx = RunContext.new("排查文件缺失")
    text = build_tool_result_text(_remote_fail(), "shell_exec", ctx)
    assert "退出码为 2" in text
    assert "参数错误" not in text
    assert "No such file" in text
    assert f"第 1/{MAX_LOCAL_CORRECTIONS} 次局部修正" in text
    # 探针/命令失败不能把「连续参数错误」计数推上去（否则 3 次就误熔断禁工具）
    assert ctx.metadata["consecutive_invalid_args"] == 0
    assert "arg_error_circuit_tripped" not in ctx.metadata


def test_remote_failures_exhaust_local_corrections_and_escalate():
    ctx = RunContext.new("同类远端失败")
    res = _remote_fail()
    t1 = build_tool_result_text(res, "shell_exec", ctx)
    assert f"第 1/{MAX_LOCAL_CORRECTIONS} 次局部修正" in t1
    t2 = build_tool_result_text(res, "shell_exec", ctx)
    t3 = build_tool_result_text(res, "shell_exec", ctx)
    assert f"第 2/{MAX_LOCAL_CORRECTIONS} 次局部修正" in t2
    assert "停止原样重试" in t3
    esc = ctx.metadata[META_ESCALATION]
    assert esc["tool"] == "shell_exec"
    assert esc["signal"] == "remote_nonzero_exit"
    assert esc["attempts"] == MAX_LOCAL_CORRECTIONS + 1
    # 三次远端失败仍不得触发参数错熔断
    assert "arg_error_circuit_tripped" not in ctx.metadata


def test_success_resets_corrections_and_pending_escalation():
    ctx = RunContext.new("修正后成功")
    for _ in range(3):
        build_tool_result_text(_remote_fail(), "shell_exec", ctx)
    assert META_ESCALATION in ctx.metadata
    ok = build_tool_result_text(ToolResult(True, "ok\n[exit_code=0]"), "shell_exec", ctx)
    assert ok == "ok\n[exit_code=0]"
    assert META_ESCALATION not in ctx.metadata
    # 成功后再失败，修正预算重新从 1/2 起算
    again = build_tool_result_text(_remote_fail(), "shell_exec", ctx)
    assert f"第 1/{MAX_LOCAL_CORRECTIONS} 次局部修正" in again
    # 成功重置连续参数错误计数（既有口径不变）
    assert ctx.metadata["consecutive_invalid_args"] == 0


def test_invalid_args_keeps_arg_counter_and_budgeted_hint():
    ctx = RunContext.new("参数非法")
    res = ToolResult(False, "", "缺少必填参数 command", error_kind=ErrorType.INVALID_ARGS.value)
    text = build_tool_result_text(res, "shell_exec", ctx)
    assert "参数错误" in text
    assert f"第 1/{MAX_LOCAL_CORRECTIONS} 次局部修正" in text
    assert ctx.metadata["consecutive_invalid_args"] == 1
    build_tool_result_text(res, "shell_exec", ctx)
    build_tool_result_text(res, "shell_exec", ctx)
    assert ctx.metadata["arg_error_circuit_tripped"] is True
    assert META_ESCALATION in ctx.metadata
    assert ctx.metadata[META_ESCALATION]["signal"] == "invalid_args"


def test_remote_exit_unknown_hint_does_not_increment_arg_counter():
    ctx = RunContext.new("通道未确认")
    res = ToolResult(False, "", "exit_code=None")
    text = build_tool_result_text(res, "shell_exec", ctx)
    assert "未取得远端退出码" in text
    assert "第 1/2 次局部修正" in text
    assert ctx.metadata["consecutive_invalid_args"] == 0


def test_remote_zero_but_failed_is_not_misreported_as_args():
    ctx = RunContext.new("本地判定失败")
    res = ToolResult(False, "done\n[exit_code=0]", "本地审计写入失败")
    text = build_tool_result_text(res, "shell_exec", ctx)
    assert "退出码为 0，但本地判定执行失败" in text
    assert "参数错误" not in text
    assert ctx.metadata["consecutive_invalid_args"] == 0


def test_policy_forbidden_gets_no_correction_hint():
    ctx = RunContext.new("策略拒绝")
    res = ToolResult(False, "", "工具被安全策略拦截：需审批", error_kind=ErrorType.FORBIDDEN.value)
    text = build_tool_result_text(res, "shell_exec", ctx)
    assert "局部修正" not in text
    assert ctx.metadata.get("observation_corrections") is None
    assert META_ESCALATION not in ctx.metadata


def test_should_reroute_observation_exhausted_adds_independent_reason():
    upgraded = should_reroute(_route(), iteration=1, consecutive_failures=0, observation_exhausted=True)
    assert upgraded is not None
    assert upgraded.strategy == ExecutionStrategy.PLAN_REPLAN
    assert "observation_correction_exhausted" in upgraded.reason_codes

    # 连败阈值已触发时不再追加观测原因：同一失败只算一条升级理由
    both = should_reroute(_route(), iteration=1, consecutive_failures=3, observation_exhausted=True)
    assert both is not None
    assert "consecutive_tool_failures" in both.reason_codes
    assert "observation_correction_exhausted" not in both.reason_codes

    # 滞回不变：已 plan_replan / 次数封顶均不升级
    assert should_reroute(
        _route(ExecutionStrategy.PLAN_REPLAN), iteration=9, consecutive_failures=0,
        observation_exhausted=True,
    ) is None


def test_repeat_call_signal_fires_once_at_threshold():
    ctx = RunContext.new("重复调用")
    ctx.current_tool_call = {"tool": "shell_exec", "args": {"command": "ls"}}
    t1 = build_tool_result_text(ToolResult(True, "a"), "shell_exec", ctx)
    t2 = build_tool_result_text(ToolResult(True, "a"), "shell_exec", ctx)
    t3 = build_tool_result_text(ToolResult(True, "a"), "shell_exec", ctx)
    t4 = build_tool_result_text(ToolResult(True, "a"), "shell_exec", ctx)
    assert t1 == "a" and t2 == "a"
    assert "已连续调用 3 次" in t3
    assert "已连续调用" not in t4
    assert ctx.metadata["observation_call_pattern"]["count"] == 4


def test_consecutive_failure_no_progress_hint_and_reset():
    ctx = RunContext.new("连续失败")
    for i in range(3):
        ctx.current_tool_call = {"tool": "shell_exec", "args": {"command": f"cmd-{i}"}}
        text = build_tool_result_text(_remote_fail(), "shell_exec", ctx)
    assert "连续 3 次工具调用失败" in text
    assert ctx.metadata["observation_no_progress"] == 3
    ok = build_tool_result_text(ToolResult(True, "ok\n[exit_code=0]"), "shell_exec", ctx)
    assert ok == "ok\n[exit_code=0]"
    assert ctx.metadata["observation_no_progress"] == 0
    ctx.current_tool_call = {"tool": "shell_exec", "args": {"command": "cmd-new"}}
    again = build_tool_result_text(_remote_fail(), "shell_exec", ctx)
    assert "连续 3 次工具调用失败" not in again
    assert ctx.metadata["observation_no_progress"] == 1


def test_maybe_runtime_reroute_consumes_escalation_once():
    ctx = RunContext.new("升级消费")
    ctx.metadata["route_decision"] = _route().to_dict()
    ctx.metadata["intention"] = {"level": "simple"}
    ctx.metadata["route_switch_count"] = 0
    for _ in range(3):
        build_tool_result_text(_remote_fail(), "shell_exec", ctx)

    payload = maybe_runtime_reroute(ctx)
    assert payload is not None
    assert payload["route"]["strategy"] == "plan_replan"
    assert "observation_correction_exhausted" in payload["route"]["reason_codes"]
    assert ctx.metadata["route_switch_count"] == 1
    assert consume_observation_escalation(ctx) is False  # 已被一次性消费

    # 再次调用不重复切换、不再累加计数
    assert maybe_runtime_reroute(ctx) is None
    assert ctx.metadata["route_switch_count"] == 1