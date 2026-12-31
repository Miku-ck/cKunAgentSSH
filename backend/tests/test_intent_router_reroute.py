"""运行时重路由滞回守卫（M0）— 只升不降、连败触发、超支触发、次数封顶防抖动。"""
from __future__ import annotations

from agent.harness.contracts import AgentConfig, RunContext
from agent.intention import IntentionResult, IntentionLevel, TaskType
from agent.intent_router import (
    MAX_ROUTE_SWITCHES,
    ExecutionStrategy,
    RouteDecision,
    build_reclassified_payload,
    should_reroute,
)


def _route(strategy=ExecutionStrategy.REACT_DIRECT, steps=3) -> RouteDecision:
    return RouteDecision(
        strategy=strategy, confidence=0.8, reason_codes=["init"],
        estimated_steps=steps, host_count=1, is_change=True,
    )


def test_should_reroute_triggers_on_consecutive_failures():
    upgraded = should_reroute(_route(), iteration=2, consecutive_failures=3)
    assert upgraded is not None
    assert upgraded.strategy == ExecutionStrategy.PLAN_REPLAN
    assert "consecutive_tool_failures" in upgraded.reason_codes
    assert upgraded.reason_codes[0] == "init"  # 保留初始原因链


def test_should_reroute_triggers_on_iteration_overrun():
    assert should_reroute(_route(steps=2), iteration=5, consecutive_failures=0, open_step_count=1) is None
    overrun = should_reroute(_route(steps=2), iteration=6, consecutive_failures=0, open_step_count=1)
    assert overrun is not None and "iteration_overrun" in overrun.reason_codes


def test_hysteresis_never_downgrades_and_stops_after_cap():
    assert should_reroute(_route(ExecutionStrategy.PLAN_REPLAN), iteration=20, consecutive_failures=9) is None
    capped = should_reroute(
        _route(), iteration=20, consecutive_failures=9, switch_count=MAX_ROUTE_SWITCHES,
    )
    assert capped is None


def test_no_signal_returns_none():
    assert should_reroute(_route(), iteration=1, consecutive_failures=1) is None


def _intention(level=IntentionLevel.MODERATE) -> IntentionResult:
    return IntentionResult(
        level=level, task_type=TaskType.DEBUG, reasoning_budget=1024,
        allow_planning_phase=False, guide_prompt="", confidence=0.9,
    )


def test_build_reclassified_payload_counts_switches_from_failures():
    ctx = RunContext.new("为什么服务起不来", config=AgentConfig())
    ctx.iteration = 4
    ctx.tool_calls_log = [
        {"tool": "shell_exec", "success": False},
        {"tool": "shell_exec", "success": None},  # 未回填条目不中断连败计数
        {"tool": "shell_exec", "success": False},
        {"tool": "shell_exec", "success": False},
    ]
    ctx.metadata["route_switch_count"] = 0
    p1 = build_reclassified_payload(ctx, _intention(), "simple")
    assert p1["reclassified"] is True and p1["previous_level"] == "simple"
    assert p1["route"]["strategy"] == "plan_replan"
    assert ctx.metadata["route_switch_count"] == 1

    # 已在 plan_replan：不重复累加切换计数
    p2 = build_reclassified_payload(ctx, _intention(), "moderate")
    assert ctx.metadata["route_switch_count"] == 1
    assert p2["route"]["strategy"] == "plan_replan"
