"""轨迹领域常量与纯函数：类型枚举、状态 Diff、循环检测、树展开。"""
from __future__ import annotations

import difflib
import json
import time
import uuid
from typing import Any

SPAN_TYPES = (
    "llm", "tool", "thought", "retrieval", "subagent", "human", "guardrail", "plan",
)

# trace.status 词表：保留 max_reached / human_help 独立终态，不归并成 failed（S9-13 口径）。
TRACE_STATUSES = (
    "running", "success", "failed", "max_reached", "human_help",
    "cancelled", "waiting_confirmation", "interrupted",
)
TERMINAL_TRACE_STATUSES = frozenset({
    "success", "failed", "max_reached", "human_help", "cancelled", "interrupted",
})

SPAN_STATUSES = ("running", "success", "failed", "interrupted")


def now_ms() -> int:
    return int(time.time() * 1000)


def new_span_id() -> str:
    return "sp_" + uuid.uuid4().hex[:20]


def new_fork_trace_id() -> str:
    return "fork_" + uuid.uuid4().hex[:16]


def preview_of(value: Any, limit: int = 120) -> str:
    """生成供树列表直接展示的单行摘要（无需读完整 blob）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_span_tree(spans: list[dict]) -> list[dict]:
    """把按 seq 排序的扁平 spans 组织成 children 树（孤儿 parent 挂到根）。"""
    nodes: dict[str, dict] = {}
    roots: list[dict] = []
    for s in sorted(spans, key=lambda x: (x.get("seq", 0), x.get("span_id", ""))):
        node = dict(s)
        node["children"] = []
        nodes[node["span_id"]] = node
    for node in nodes.values():
        pid = node.get("parent_id")
        if pid and pid in nodes and pid != node["span_id"]:
            nodes[pid]["children"].append(node)
        else:
            roots.append(node)
    return roots


def preorder_rows(spans: list[dict]) -> list[dict]:
    """先序遍历展开（含 depth / has_children），供瀑布列表与 Diff 使用。"""
    tree = build_span_tree(spans)
    out: list[dict] = []

    def walk(node: dict, depth: int) -> None:
        row = {k: v for k, v in node.items() if k != "children"}
        row["depth"] = depth
        row["has_children"] = bool(node["children"])
        out.append(row)
        for child in node["children"]:
            walk(child, depth + 1)

    for root in tree:
        walk(root, 0)
    return out


def _args_text(args_raw: Any) -> str:
    if isinstance(args_raw, str):
        try:
            obj = json.loads(args_raw)
            return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
        except (json.JSONDecodeError, TypeError):
            return args_raw
    return json.dumps(args_raw if args_raw is not None else {}, sort_keys=True,
                      ensure_ascii=False, default=str)


def detect_tool_loop(spans: list[dict], threshold: int = 3) -> dict | None:
    """检测连续同一工具且参数高度相似的重复调用（跨非工具 Span 不中断计数）。

    返回 {"span_ids", "tool", "count", "similarity", "text"} 或 None。
    """
    tools = [s for s in spans if s.get("span_type") == "tool"]
    tools.sort(key=lambda s: (s.get("start_ms", 0), s.get("seq", 0)))
    if len(tools) < threshold:
        return None

    best: dict | None = None
    run_group: list[dict] = []
    base_text = ""

    def flush_group() -> None:
        nonlocal best
        if len(run_group) >= threshold:
            has_failure = any(s.get("status") in ("failed", "interrupted") for s in run_group)
            sims = []
            for prev, cur in zip(run_group, run_group[1:]):
                sims.append(difflib.SequenceMatcher(
                    None, _args_text(prev.get("input")), _args_text(cur.get("input"))
                ).ratio())
            sim = min(sims) if sims else 1.0
            if has_failure or sim >= 0.98:
                if best is None or len(run_group) > best["count"]:
                    name = run_group[0].get("name", "tool")
                    best = {
                        "span_ids": [s["span_id"] for s in run_group],
                        "tool": name,
                        "count": len(run_group),
                        "similarity": round(sim, 3),
                        "text": f"疑似工具死循环：{name} 连续调用 {len(run_group)} 次"
                                f"（参数最低相似度 {sim:.0%}，失败 {sum(1 for s in run_group if s.get('status') != 'success')} 次）",
                    }
        run_group.clear()

    for s in tools:
        tname = s.get("name", "")
        if not run_group or run_group[0].get("name") == tname:
            if not run_group:
                base_text = _args_text(s.get("input"))
            sim = difflib.SequenceMatcher(None, base_text, _args_text(s.get("input"))).ratio()
            if not run_group or sim >= 0.9:
                run_group.append(s)
                continue
            flush_group()
            run_group.append(s)
            base_text = _args_text(s.get("input"))
        else:
            flush_group()
            run_group.append(s)
            base_text = _args_text(s.get("input"))
    flush_group()
    return best
