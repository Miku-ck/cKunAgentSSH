"""M0 路由策略命中与升级统计（T4 可观测小工具）。

数据来源：轨迹独立存储域的 `trace_spans`。`TraceRunSession._on_intention` 把每条
intention 事件（首轮 / 重分类 / 运行期重路由）的完整 payload 落为
`name='intention.classify'` 的 span，output_json 里带 `route`（strategy /
phase / reason_codes / estimated_steps / host_count / is_change）。本模块只读聚合：

- strategies：每个 trace 最终生效的策略分布（最后一次带 route 的 intention）；
- initial_strategies：每个 trace 首轮策略分布（看规则命中是否偏差）；
- upgrades_to_plan：首轮非 plan_replan、最终升级为 plan_replan 的 run 数；
- reclassified_runs：出现过 `reclassified=true` 事件（重分类/运行期升级）的 run 数；
- phases / reason_codes：路由相位与原因码命中计数。

不新增表、不写库、不改 database.py；CLI：
    cd backend && python -m agent.route_stats [--json] [--limit 50000]
"""
from __future__ import annotations

import json
from typing import Any

from agent_trace import store as trace_store
from db._conn import _get_conn

_STRATEGIES = ("react_direct", "plan_replan", "parallel_fanout")


def collect_route_stats(*, limit_spans: int = 50000) -> dict[str, Any]:
    """聚合 trace_spans 里的路由决策；无数据返回零值骨架（不抛）。"""
    trace_store.ensure_tables()
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT trace_id, seq, output_json FROM trace_spans"
            " WHERE name = 'intention.classify' AND output_json IS NOT NULL"
            " ORDER BY trace_id, seq LIMIT ?",
            (int(limit_spans),),
        ).fetchall()
    finally:
        conn.close()

    per_trace: dict[str, list[dict[str, Any]]] = {}
    decisions = 0
    for row in rows:
        try:
            out = json.loads(row["output_json"] or "{}")
        except (TypeError, ValueError):
            continue
        route = out.get("route") if isinstance(out, dict) else None
        if not isinstance(route, dict) or not route.get("strategy"):
            continue
        decisions += 1
        per_trace.setdefault(str(row["trace_id"]), []).append({"route": route, "out": out})

    strategies = {name: 0 for name in _STRATEGIES}
    initial = {name: 0 for name in _STRATEGIES}
    phases: dict[str, int] = {}
    reasons: dict[str, int] = {}
    upgrades_to_plan = 0
    reclassified_runs = 0
    for spans in per_trace.values():
        first = str(spans[0]["route"].get("strategy") or "")
        last = str(spans[-1]["route"].get("strategy") or "")
        if first in initial:
            initial[first] += 1
        if last in strategies:
            strategies[last] += 1
        if any(bool(s["out"].get("reclassified")) for s in spans):
            reclassified_runs += 1
        if first != last and last == "plan_replan":
            upgrades_to_plan += 1
        for s in spans:
            phase = str(s["route"].get("phase") or "")
            if phase:
                phases[phase] = phases.get(phase, 0) + 1
            for code in s["route"].get("reason_codes") or []:
                key = str(code)
                reasons[key] = reasons.get(key, 0) + 1

    return {
        "runs": len(per_trace),
        "decisions": decisions,
        "strategies": strategies,
        "initial_strategies": initial,
        "upgrades_to_plan": upgrades_to_plan,
        "reclassified_runs": reclassified_runs,
        "phases": dict(sorted(phases.items())),
        "reason_codes": dict(sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def format_route_stats(stats: dict[str, Any]) -> str:
    """把统计结果渲染成便于直接阅读的中文摘要。"""
    lines = [
        f"路由统计：runs={stats.get('runs', 0)} decisions={stats.get('decisions', 0)}",
        f"最终策略：{json.dumps(stats.get('strategies', {}), ensure_ascii=False)}",
        f"首轮策略：{json.dumps(stats.get('initial_strategies', {}), ensure_ascii=False)}",
        f"升级为计划策略：{stats.get('upgrades_to_plan', 0)} 次 / 重分类 run："
        f"{stats.get('reclassified_runs', 0)} 个",
        f"相位命中：{json.dumps(stats.get('phases', {}), ensure_ascii=False)}",
        f"原因码：{json.dumps(stats.get('reason_codes', {}), ensure_ascii=False)}",
    ]
    return "\n".join(lines)


def _main(argv: list[str] | None = None) -> int:
    import argparse
    import database as db
    from config import settings

    parser = argparse.ArgumentParser(description="汇总轨迹中的 M0 路由策略命中与升级分布")
    parser.add_argument("--limit", type=int, default=50000, help="最多扫描的 intention span 数")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    db.init_db(settings.db_path)
    stats = collect_route_stats(limit_spans=args.limit)
    print(json.dumps(stats, ensure_ascii=False, indent=2) if args.json else format_route_stats(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
