"""执行策略路由（M0）— 钉住任务类型/复杂度/主机数到执行拓扑的映射矩阵。"""
from __future__ import annotations

import pytest

from agent.harness.contracts import AgentConfig, RunContext, TraceEvent
from agent.harness.telemetry import SSEAdapter
from agent.intention import IntentionResult, IntentionLevel, TaskType
from agent.intent_router import (
    ExecutionStrategy,
    apply_initial_intention,
    clamp_reasoning_budget,
    estimate_host_count,
    route_task,
)


def _intention(
    level: IntentionLevel,
    task_type: TaskType,
    *,
    confidence: float = 0.85,
    is_change: bool = False,
    budget: int | None = 1024,
    allow_plan: bool = False,
) -> IntentionResult:
    return IntentionResult(
        level=level,
        task_type=task_type,
        reasoning_budget=budget,
        allow_planning_phase=allow_plan,
        guide_prompt="",
        confidence=confidence,
        is_change=is_change,
    )


@pytest.mark.parametrize(
    "level,task_type,is_change,host_count,expected",
    [
        (IntentionLevel.TRIVIAL, TaskType.QUERY, False, 1, ExecutionStrategy.REACT_DIRECT),
        (IntentionLevel.SIMPLE, TaskType.MODIFY, True, 1, ExecutionStrategy.REACT_DIRECT),
        (IntentionLevel.DEBUG, TaskType.DEBUG, True, 1, ExecutionStrategy.REACT_DIRECT),
        (IntentionLevel.DEBUG, TaskType.DEBUG, False, 5, ExecutionStrategy.REACT_DIRECT),
        (IntentionLevel.COMPLEX, TaskType.QUERY, False, 5, ExecutionStrategy.PARALLEL_FANOUT),
        (IntentionLevel.COMPLEX, TaskType.IMPLEMENT, True, 5, ExecutionStrategy.PLAN_REPLAN),
        (IntentionLevel.COMPLEX, TaskType.REFACTOR, True, 1, ExecutionStrategy.PLAN_REPLAN),
        (IntentionLevel.TRIVIAL, TaskType.CONVERSATION, False, 1, ExecutionStrategy.REACT_DIRECT),
        (IntentionLevel.MODERATE, TaskType.RESEARCH, False, 1, ExecutionStrategy.PLAN_REPLAN),
    ],
)
def test_route_task_matrix(level, task_type, is_change, host_count, expected):
    task_text = "先收集现状然后修改配置再验证" if level == IntentionLevel.MODERATE else ""
    decision = route_task(_intention(level, task_type, is_change=is_change), task_text, host_count)
    assert decision.strategy == expected
    assert decision.host_count == host_count
    assert decision.reason_codes


def test_moderate_low_confidence_or_short_chain_stays_react():
    short = route_task(_intention(IntentionLevel.MODERATE, TaskType.IMPLEMENT), "改个参数", 1)
    assert short.strategy == ExecutionStrategy.REACT_DIRECT
    low_conf = route_task(
        _intention(IntentionLevel.MODERATE, TaskType.IMPLEMENT, confidence=0.4),
        "先查 A 然后查 B 再查 C 接着查 D", 1,
    )
    assert low_conf.strategy == ExecutionStrategy.REACT_DIRECT


def test_estimate_host_count_prefers_declared_and_ip_union():
    assert estimate_host_count("查这 8 台服务器的负载", "") == 8
    assert estimate_host_count("对比 10.0.0.1 与 10.0.0.2", "") == 2
    assert estimate_host_count("看看内存", "sess-1") == 1


@pytest.mark.parametrize(
    "budget,model_max,expected",
    [
        (1024, 4096, 1024),
        (8192, 4096, 4096),
        (None, 4096, 4096),
        (2048, None, 2048),
        (None, None, None),
    ],
)
def test_clamp_reasoning_budget(budget, model_max, expected):
    assert clamp_reasoning_budget(budget, model_max) == expected


def test_apply_initial_intention_updates_context_and_sse_projection():
    ctx = RunContext.new("先排查 A 然后修复 B", config=AgentConfig(), ssh_session_id="s1")
    ctx.config.max_reasoning_tokens = 4096
    intention = _intention(
        IntentionLevel.COMPLEX, TaskType.REFACTOR,
        budget=8192, allow_plan=True, is_change=True,
    )
    payload = apply_initial_intention(ctx, intention, 4096)
    assert ctx.config.max_reasoning_tokens == 4096  # 钳到模型上限
    assert ctx.config.allow_planning_phase is True
    assert ctx.metadata["route_decision"]["strategy"] == "plan_replan"
    assert payload["route"]["strategy"] == "plan_replan"

    sse = SSEAdapter.to_sse_dict(TraceEvent(
        kind="intention", source="driver", run_id=ctx.run_id, iteration=0, payload=payload,
    ))
    assert sse["type"] == "intention"
    assert sse["intention"]["route"]["strategy"] == "plan_replan"
    assert sse["intention"]["level"] == "complex"
