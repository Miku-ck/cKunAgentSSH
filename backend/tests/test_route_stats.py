"""T4：M0 路由策略命中统计（trace_spans 只读聚合）。"""
from __future__ import annotations

import json

import pytest

import database as db
from agent import route_stats
from agent_trace import store as trace_store
from db._conn import _get_conn


@pytest.fixture
def stats_db(tmp_path):
    db.init_db(str(tmp_path / "route-stats.db"))
    trace_store._reset_memo_for_tests()
    yield
    trace_store._reset_memo_for_tests()


def _span(span_id: str, trace_id: str, seq: int, payload: dict) -> None:
    trace_store.ensure_tables()
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT INTO trace_spans"
            " (span_id, trace_id, seq, span_type, name, status, start_ms, output_json, updated_at)"
            " VALUES (?, ?, ?, 'thought', 'intention.classify', 'success', 0, ?, 'now')",
            (span_id, trace_id, seq, json.dumps(payload, ensure_ascii=False)),
        )
        conn.commit()
    finally:
        conn.close()


def _route(strategy: str, *, reasons=None, phase: str = "") -> dict:
    route = {
        "strategy": strategy, "confidence": 0.8, "reason_codes": reasons or [],
        "estimated_steps": 3, "host_count": 1, "is_change": False,
    }
    if phase:
        route["phase"] = phase
    return route


def test_collect_route_stats_aggregates_final_initial_and_upgrades(stats_db):
    _span("s1", "t-react", 1, {"route": _route("react_direct", reasons=["lightweight_direct"])})
    _span("s2", "t-plan", 1, {"route": _route("react_direct", reasons=["complex_plan_replan"])})
    _span("s3", "t-plan", 2, {
        "route": _route("plan_replan", reasons=["complex_plan_replan", "consecutive_tool_failures"],
                        phase="planning"),
        "reclassified": True,
    })
    _span("s4", "t-fanout", 1, {"route": _route("parallel_fanout", reasons=["multi_host_readonly_fanout"])})
    # 不带 route 的旧事件（或重分类只有意图无路由）不计入
    _span("s5", "t-legacy", 1, {"level": "simple"})

    stats = route_stats.collect_route_stats()
    assert stats["runs"] == 3
    assert stats["decisions"] == 4
    assert stats["initial_strategies"] == {
        "react_direct": 2, "plan_replan": 0, "parallel_fanout": 1,
    }
    assert stats["strategies"] == {
        "react_direct": 1, "plan_replan": 1, "parallel_fanout": 1,
    }
    assert stats["upgrades_to_plan"] == 1
    assert stats["reclassified_runs"] == 1
    assert stats["phases"] == {"planning": 1}
    assert stats["reason_codes"]["complex_plan_replan"] == 2
    text = route_stats.format_route_stats(stats)
    assert "runs=3" in text and "plan_replan" in text


def test_collect_route_stats_empty_db_returns_zero_skeleton(stats_db):
    stats = route_stats.collect_route_stats()
    assert stats["runs"] == 0 and stats["decisions"] == 0
    assert set(stats["strategies"]) == {"react_direct", "plan_replan", "parallel_fanout"}
