"""T5：无人值守只读扇出路由 — 多机只读放行 parallel_fanout，永不启用 plan_replan。"""
from __future__ import annotations

import pytest

from agent.intent_router import headless_readonly_route


def test_multi_host_readonly_task_gets_parallel_fanout_route():
    route = headless_readonly_route(
        "巡检 10.0.0.1、10.0.0.2、10.0.0.3 三台服务器的负载、内存和磁盘", "ssh-cur")
    assert route is not None
    assert route["strategy"] == "parallel_fanout"
    assert route["host_count"] == 3 and route["is_change"] is False
    assert "multi_host_readonly_fanout" in route["reason_codes"]


def test_multi_host_change_task_never_gets_plan_or_fanout():
    # 变更类多主机任务：既不能进只读扇出（不是只读），也绝不能进 plan_replan（无人可批准）
    route = headless_readonly_route(
        "在 10.0.0.1 10.0.0.2 10.0.0.3 三台服务器上部署并重启 nginx", "ssh-cur")
    assert route is None


def test_single_host_and_complex_plan_tasks_stay_legacy_headless():
    assert headless_readonly_route("帮我检查一下当前机器磁盘", "ssh-cur") is None
    assert headless_readonly_route(
        "对 10.0.0.1 做容量规划：先排查磁盘、再整理目录、最后输出迁移方案与验证步骤", "ssh-cur"
    ) is None
    # 两台主机不足 FANOUT_MIN_HOSTS
    assert headless_readonly_route("对比 10.0.0.1 与 10.0.0.2 的负载与磁盘", "ssh-cur") is None


@pytest.mark.asyncio
async def test_harness_run_wires_route_decision_and_host_map_into_metadata():
    """Harness.run 显式 route_decision 参数写入 ctx.metadata，供 StrategyController 消费。"""
    from agent.cost_tracker import CostTracker
    from agent.harness import Harness, HarnessConfig
    from agent.tools import ToolRegistry

    captured: dict = {}

    class _Driver:
        async def drive(self, ctx, harness):
            captured["route"] = ctx.metadata.get("route_decision")
            captured["hosts"] = ctx.metadata.get("host_session_map")
            captured["switches"] = ctx.metadata.get("route_switch_count")
            if False:
                yield None

    harness = Harness(HarnessConfig(model="m"))
    harness.driver = _Driver()
    harness.assemble(type("C", (), {})(), ToolRegistry(), CostTracker(model_id="m"))
    route = {
        "strategy": "parallel_fanout", "confidence": 0.5,
        "reason_codes": ["multi_host_readonly_fanout"], "estimated_steps": 1,
        "host_count": 3, "is_change": False,
    }
    async for _ in harness.run(
        task="巡检三台", conversation_id="", run_id="run-headless-fanout",
        route_decision=route, host_session_map={"10.0.0.1": "s1"},
    ):
        pass
    assert captured["route"] == route
    assert captured["hosts"] == {"10.0.0.1": "s1"}
    assert captured["switches"] == 0
