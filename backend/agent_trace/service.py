"""轨迹读模型与消费服务：详情聚合、历史 run 降级投影、Diff、离线 Fork。"""
from __future__ import annotations

import json
import logging
from typing import Any

from . import store
from .collector import get_collector
from .model import (
    build_span_tree, detect_tool_loop, new_fork_trace_id, new_span_id, now_ms, preview_of,
)
from .stream import collect_tool_schemas, project_trace_stream

logger = logging.getLogger(__name__)


def _parse_json(text: Any, default: Any) -> Any:
    if not isinstance(text, str) or not text:
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text


def _merge_trace(db_t: dict | None, live_t: dict | None) -> dict | None:
    if db_t is None and live_t is None:
        return None
    if db_t is None:
        return dict(live_t)
    if live_t is None:
        return dict(db_t)
    merged = dict(db_t)
    merged.update(live_t)
    # 人工评分/反馈以 DB 为准（内存 live_trace 可能是标注前生成的快照）
    merged["score"] = db_t.get("score")
    merged["feedback"] = db_t.get("feedback", "")
    merged["dropped_events"] = max(int(db_t.get("dropped_events") or 0),
                                   int(live_t.get("dropped_events") or 0))
    return merged


def _status_from_run(run_status: str) -> str:
    return {
        "completed": "success", "failed": "failed", "cancelled": "cancelled",
        "max_reached": "max_reached", "human_help": "human_help",
        "waiting_confirmation": "waiting_confirmation", "running": "running",
    }.get(str(run_status or ""), "interrupted")


def _legacy_bundle(run_id: str) -> dict | None:
    """为升级前无新表数据的 run 合成 Span 投影（旧接口与历史数据 100% 可读）。"""
    import database as db

    run = db.get_agent_run(run_id)
    if not run:
        return None
    tc_rows = db.get_tool_calls(run_id) or []
    from datetime import datetime

    start_ms = 0
    raw_start = run.get("started_at") or ""
    try:
        start_ms = int(datetime.fromisoformat(raw_start).replace(tzinfo=None).timestamp() * 1000)
    except (ValueError, TypeError):
        start_ms = now_ms()
    end_raw = run.get("completed_at")
    end_ms = None
    if end_raw:
        try:
            end_ms = int(datetime.fromisoformat(end_raw).replace(tzinfo=None).timestamp() * 1000)
        except (ValueError, TypeError):
            end_ms = None

    status = _status_from_run(run.get("status", ""))
    spans: list[dict] = []
    cursor_ms = start_ms
    for idx, tc in enumerate(tc_rows):
        ok = tc.get("success")
        s_status = "interrupted" if ok is None else ("success" if ok else "failed")
        dur = int(tc.get("duration_ms") or 0)
        args_val = _parse_json(tc.get("arguments"), tc.get("arguments"))
        st = cursor_ms
        cursor_ms = max(cursor_ms, st + dur)
        spans.append({
            "span_id": f"legacy_tc_{tc.get('id')}",
            "trace_id": run_id,
            "parent_id": None,
            "seq": idx + 1,
            "span_type": "tool",
            "name": str(tc.get("tool_name") or "tool"),
            "status": s_status,
            "start_ms": st,
            "end_ms": st + dur,
            "duration_ms": dur,
            "model": "",
            "tokens_in": 0, "tokens_out": 0, "tokens_reasoning": 0, "cost_usd": 0.0,
            "input": args_val, "output": tc.get("result"),
            "input_preview": preview_of(args_val, 140),
            "output_preview": preview_of(tc.get("result"), 140),
            "error": tc.get("result") if s_status == "failed" else "",
            "state_diff": [],
            "meta": {
                "iteration": tc.get("iteration"), "legacy": True,
                "tool_call_id": str(tc.get("id") or ""),
                "synthetic_offset": True,
            },
            "thumb": None, "annotation": "",
        })

    sh = _parse_json(run.get("state_history"), []) or []
    tokens_in = int(run.get("prompt_tokens") or 0)
    tokens_out = int(run.get("completion_tokens") or 0)
    trace = {
        "trace_id": run_id,
        "conversation_id": run.get("conversation_id", ""),
        "goal": run.get("task", ""),
        "status": status,
        "model": run.get("model_used") or "",
        "agent_version": "legacy",
        "permission_mode": "",
        "environment": "",
        "tags": ["旧格式轨迹"],
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_reasoning": 0,
        "cost_usd": float(run.get("cost_usd") or 0.0),
        "duration_ms": int(run.get("duration_ms") or (end_ms - start_ms if end_ms else 0) or 0),
        "span_count": len(spans),
        "tool_count": len(spans),
        "tool_fail_count": sum(1 for s in spans if s["status"] == "failed"),
        "llm_count": 0,
        "dropped_events": 0,
        "score": None, "feedback": "",
        "final_output": "",
        "error": "",
        "forked_from": "", "fork_span_id": "",
        "start_ms": start_ms, "end_ms": end_ms,
        "created_at": raw_start, "updated_at": end_raw or raw_start,
        "_legacy_state_history": sh,
    }
    loop_alert = detect_tool_loop(spans)
    stream, _ctx = project_trace_stream(spans, loop_alert)
    return {
        "source": "legacy",
        "trace": trace,
        "spans": _to_rows(spans),
        "loop_alert": loop_alert,
        "events": [],
        "state_history": sh,
        "stream": stream,
        "tool_schemas": {},
    }


def _to_rows(spans: list[dict]) -> list[dict]:
    """预序展开（带 depth / has_children），供前端树+瀑布直接渲染。"""
    from .model import preorder_rows
    return preorder_rows(spans)


def _enrich_running_trace(trace: dict) -> dict:
    import database as db

    run = db.get_agent_run(trace["trace_id"])
    if run:
        if not trace.get("model"):
            trace["model"] = run.get("model_used") or ""
        if trace.get("status") == "running" and run.get("status") not in ("running", "init"):
            # 新表收尾若因进程中断滞后，以 agent_runs 终态校正（非崩溃滞留 running）
            st = _status_from_run(run.get("status", ""))
            if st != "running":
                trace["status"] = st
        if trace.get("tokens_in", 0) == 0 and trace.get("tokens_out", 0) == 0:
            trace["tokens_in"] = int(run.get("prompt_tokens") or 0)
            trace["tokens_out"] = int(run.get("completion_tokens") or 0)
            if not trace.get("cost_usd"):
                trace["cost_usd"] = float(run.get("cost_usd") or 0.0)
    return trace


def _projection_spans(light_spans: list[dict]) -> list[dict]:
    """仅为后端投影补齐 LLM 外置 input（工具大对象不读 blob），返回独立副本。"""
    need = [
        s["input_blob_hash"] for s in light_spans
        if s.get("span_type") == "llm" and s.get("input") is None and s.get("input_blob_hash")
    ]
    blobs = store.get_blobs(need) if need else {}
    out: list[dict] = []
    for s in light_spans:
        row = dict(s)
        h = s.get("input_blob_hash") or ""
        if s.get("input") is None and h and h in blobs:
            parsed = _parse_json(blobs[h], None)
            if isinstance(parsed, dict):
                row["input"] = parsed
        out.append(row)
    return out


def get_trace_bundle(trace_id: str, resolve_all: bool = False) -> dict | None:
    """读取轨迹包（默认懒加载大对象：外置 blob 的 input/output 以 None + hash 返回）。

    消息流与上下文增量在后端基于完整 LLM 输入投影好随包下发，前端仅在被点击且
    字段外置时才调 ``GET /traces/{id}/spans/{sid}`` 拉单 Span 全文。导出/Diff/Fork
    传 ``resolve_all=True`` 获取全量还原的完整 Span。
    """
    db_t = store.get_trace(trace_id)
    live_t = get_collector().get_live_trace(trace_id)
    trace = _merge_trace(db_t, live_t)
    if trace is None:
        return _legacy_bundle(trace_id)

    db_spans = store.get_spans(trace_id, resolve=resolve_all)
    merged_spans = get_collector().overlay_spans(trace_id, db_spans)
    trace = _enrich_running_trace(trace)
    # 按最新 span 集合刷新计数（运行中可能还有未回写 trace 行的 span）
    trace["span_count"] = len(merged_spans)
    trace["tool_count"] = sum(1 for s in merged_spans if s["span_type"] == "tool")
    trace["llm_count"] = sum(1 for s in merged_spans if s["span_type"] == "llm")

    if resolve_all:
        loop_alert = detect_tool_loop(merged_spans)
        stream, schemas = [], {}
    else:
        proj_spans = _projection_spans(merged_spans)
        loop_alert = detect_tool_loop(proj_spans)
        stream, ctx_deltas = project_trace_stream(
            proj_spans, loop_alert, task_goal=str(trace.get("goal") or ""),
        )
        for s in merged_spans:
            if s.get("span_type") == "llm" and s["span_id"] in ctx_deltas:
                s["ctx_delta"] = ctx_deltas[s["span_id"]]
        schemas = collect_tool_schemas(proj_spans)

    return {
        "source": "store",
        "trace": trace,
        "spans": _to_rows(merged_spans),
        "loop_alert": loop_alert,
        "events": store.list_events(trace_id, limit=1000),
        "state_history": [],
        "collector_stats": get_collector().stats(),
        "stream": stream,
        "tool_schemas": schemas,
    }


def get_span_detail(trace_id: str, span_id: str) -> dict | None:
    """单 Span 全文详情（按需解析该 Span 的 blob；优先合并 live 内存最新状态）。"""
    db_s = store.get_span(trace_id, span_id)
    merged = get_collector().overlay_spans(trace_id, [db_s] if db_s else [])
    row = next((s for s in merged if s.get("span_id") == span_id), None)
    if row is not None:
        return row
    legacy = _legacy_bundle(trace_id)
    if legacy:
        return next((s for s in legacy["spans"] if s.get("span_id") == span_id), None)
    return None


def _legacy_run_to_list_item(run: dict) -> dict:
    """历史 agent_runs 行映射为工作台列表项（status 归一到新口径，详情走 _legacy_bundle）。"""
    from datetime import datetime
    raw_start = run.get("started_at") or ""
    raw_end = run.get("completed_at") or ""
    start_ms = 0
    end_ms = None
    try:
        start_ms = int(datetime.fromisoformat(raw_start).replace(tzinfo=None).timestamp() * 1000)
    except (ValueError, TypeError):
        start_ms = 0
    if raw_end:
        try:
            end_ms = int(datetime.fromisoformat(raw_end).replace(tzinfo=None).timestamp() * 1000)
        except (ValueError, TypeError):
            end_ms = None
    tool_count = int(run.get("tool_call_count") or 0)
    total_tokens = int(run.get("total_tokens") or 0)
    return {
        "trace_id": run["id"], "conversation_id": run.get("conversation_id", ""),
        "goal": run.get("task") or "", "status": _status_from_run(run.get("status", "")),
        "model": run.get("model_used") or "", "agent_version": "legacy",
        "permission_mode": run.get("mode") or "", "environment": "",
        "tags": ["旧格式轨迹"], "tokens_in": total_tokens, "tokens_out": 0,
        "tokens_reasoning": 0, "cost_usd": float(run.get("cost_usd") or 0.0),
        "duration_ms": int(run.get("duration_ms") or (end_ms - start_ms if end_ms else 0) or 0),
        "span_count": tool_count, "tool_count": tool_count, "tool_fail_count": 0,
        "llm_count": 0, "dropped_events": 0, "score": None, "feedback": "",
        "final_output": "", "error": "", "forked_from": "", "fork_span_id": "",
        "start_ms": start_ms, "end_ms": end_ms,
        "created_at": raw_start, "updated_at": raw_end or raw_start, "source": "legacy",
    }


def list_traces_page(status: str | None = None, q: str | None = None,
                     limit: int = 50, offset: int = 0) -> dict:
    """左侧 Trace 列表：新表 trace_runs + 运行中内存镜像 + 升级前 agent_runs 合并去重。

    老 run 不在新表建 span 行，若列表只查新表会让升级前的历史轨迹整批消失；
    已在新表的 run_id 不重复收 legacy 项，详情由 get_trace_bundle 分流。
    """
    import database as db

    collector = get_collector()
    with collector._mirror_lock:
        live_all = [dict(t) for t in collector._live_traces.values()]
    fetch_limit = min(max(limit + offset + len(live_all) + 100, 300), 1000)
    db_items = store.list_traces(status=None, q=None, limit=fetch_limit, offset=0)
    merged: dict[str, dict] = {
        t["trace_id"]: {**_merge_trace(t, collector.get_live_trace(t["trace_id"])), "source": "store"}
        for t in db_items
    }
    for t in live_all:
        if t["trace_id"] not in merged:
            merged[t["trace_id"]] = {**t, "source": "store"}
    try:
        for r in db.get_agent_runs(limit=fetch_limit, offset=0):
            if r.get("id") and r["id"] not in merged:
                merged[r["id"]] = _legacy_run_to_list_item(r)
    except Exception as e:
        logger.warning("历史 agent_runs 合并到轨迹列表失败（降级为仅新表）: %s", e)

    q_norm = (q or "").strip().lower()
    filtered = []
    for t in merged.values():
        st = t.get("status") or ""
        if status == "success" and st not in ("success", "completed"):
            continue
        if status == "failed" and st != "failed":
            continue
        if status == "running" and st not in ("running", "in_progress"):
            continue
        if status and status not in ("success", "failed", "running") and st != status:
            continue
        if q_norm and q_norm not in (
            (t.get("goal") or "") + t["trace_id"] + (t.get("model") or "") + (t.get("final_output") or "")
        ).lower():
            continue
        filtered.append(t)
    filtered.sort(key=lambda x: (x.get("start_ms", 0), x["trace_id"]), reverse=True)
    page_items = filtered[offset:offset + limit]
    titles = store.conversation_titles()
    for it in page_items:
        it["conversation_title"] = titles.get(str(it.get("conversation_id") or ""), "")
    return {"items": page_items, "total": len(filtered)}


# ── Trace Diff（LCS 对齐 + 变更归因）──────────────────────────────────────


def _sig(span: dict) -> tuple[str, str]:
    st = span.get("span_type", "")
    name = span.get("name", "")
    if st == "llm":
        # LLM span 名称含模型名；对齐只看调用类型
        return ("llm", "llm")
    return (st, name)


def _lcs_pairs(a: list[dict], b: list[dict]) -> list[tuple[int | None, int | None]]:
    n, m = len(a), len(b)
    if n > 600 or m > 600:
        return [(i if i < n else None, i if i < m else None) for i in range(max(n, m))]
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    sa = [_sig(s) for s in a]
    sb = [_sig(s) for s in b]
    for i in range(n - 1, -1, -1):
        row, nxt = dp[i], dp[i + 1]
        ai = sa[i]
        for j in range(m - 1, -1, -1):
            row[j] = nxt[j + 1] + 1 if ai == sb[j] else max(nxt[j], row[j + 1])
    pairs: list[tuple[int | None, int | None]] = []
    i = j = 0
    while i < n and j < m:
        if sa[i] == sb[j]:
            pairs.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            pairs.append((i, None))
            i += 1
        else:
            pairs.append((None, j))
            j += 1
    while i < n:
        pairs.append((i, None))
        i += 1
    while j < m:
        pairs.append((None, j))
        j += 1
    return pairs


def _span_brief(s: dict | None) -> dict | None:
    if s is None:
        return None
    return {
        "span_id": s.get("span_id"), "span_type": s.get("span_type"),
        "name": s.get("name"), "status": s.get("status"),
        "duration_ms": s.get("duration_ms", 0), "seq": s.get("seq", 0),
        "input_preview": s.get("input_preview", ""),
        "output_preview": s.get("output_preview", ""),
        "model": s.get("model", ""),
    }


def diff_between(a_id: str, b_id: str) -> dict | None:
    ba, bb = get_trace_bundle(a_id, resolve_all=True), get_trace_bundle(b_id, resolve_all=True)
    if ba is None or bb is None:
        return None
    sa = sorted(ba["spans"], key=lambda s: s.get("seq", 0))
    sb = sorted(bb["spans"], key=lambda s: s.get("seq", 0))
    rows: list[dict] = []
    summary = {"same": 0, "changed": 0, "only_a": 0, "only_b": 0}
    first_div_idx: int | None = None

    for ia, ib in _lcs_pairs(sa, sb):
        a = sa[ia] if ia is not None else None
        b = sb[ib] if ib is not None else None
        reasons: list[str] = []
        if a is None:
            kind = "only_b"
            summary["only_b"] += 1
        elif b is None:
            kind = "only_a"
            summary["only_a"] += 1
        else:
            if a.get("status") != b.get("status"):
                reasons.append("status")
            if a.get("input_preview") != b.get("input_preview"):
                reasons.append("input")
            if a.get("output_preview") != b.get("output_preview"):
                reasons.append("output")
            kind = "changed" if reasons else "same"
            summary[kind] += 1
        is_first = False
        if kind != "same" and first_div_idx is None:
            first_div_idx = len(rows)
            is_first = True
        rows.append({
            "index": len(rows), "kind": kind, "reasons": reasons,
            "is_first_divergence": is_first, "a": _span_brief(a), "b": _span_brief(b),
        })
    return {
        "a": {"trace_id": a_id, "goal": ba["trace"]["goal"], "status": ba["trace"]["status"], "span_count": len(sa)},
        "b": {"trace_id": b_id, "goal": bb["trace"]["goal"], "status": bb["trace"]["status"], "span_count": len(sb)},
        "summary": {**summary, "first_divergence_index": first_div_idx},
        "rows": rows,
    }


# ── 离线 Fork 推演（不执行真实模型/命令，安全可复现）──────────────────────


def execute_fork(trace_id: str, anchor_span_id: str, mode: str = "mock",
                 value: Any = None) -> dict | None:
    bundle = get_trace_bundle(trace_id, resolve_all=True)
    if bundle is None:
        return None
    src_trace = bundle["trace"]
    seq_spans = sorted(bundle["spans"], key=lambda s: s.get("seq", 0))
    anchor = next((s for s in seq_spans if s["span_id"] == anchor_span_id), None)
    if anchor is None:
        raise ValueError("锚点 Span 不存在")

    new_tid = new_fork_trace_id()
    now = now_ms()
    offset = now - int(src_trace["start_ms"])
    reused_count = 0

    copied: list[dict] = []
    id_map: dict[str, str] = {}
    for s in seq_spans:
        if s.get("seq", 0) >= anchor.get("seq", 0):
            break
        ns = dict(s)
        old_id = s["span_id"]
        nid = new_span_id()
        id_map[old_id] = nid
        ns["span_id"] = nid
        ns["trace_id"] = new_tid
        ns["parent_id"] = id_map.get(s.get("parent_id") or "")
        ns["meta"] = {**(s.get("meta") or {}), "reused": True}
        ns["start_ms"] = int(s["start_ms"]) + offset
        if ns.get("end_ms") is not None:
            ns["end_ms"] = int(ns["end_ms"]) + offset
        # 复用前 K-1 步缓存：不产生新 LLM token / 新成本
        ns["cost_usd"] = 0.0
        ns.pop("_input_prep", None)
        ns.pop("_output_prep", None)
        copied.append(ns)
        reused_count += 1

    # 预先确定 mock 实际作用的工具 Span（锚点非工具时取其后的第一个工具节点）
    mock_target_old_id = ""
    if mode != "prompt":
        if anchor.get("span_type") == "tool":
            mock_target_old_id = anchor["span_id"]
        else:
            nxt_tool = next(
                (s for s in seq_spans
                 if s.get("seq", 0) >= anchor.get("seq", 0) and s.get("span_type") == "tool"),
                None,
            )
            mock_target_old_id = nxt_tool["span_id"] if nxt_tool else anchor["span_id"]
    parsed_mock = _parse_json(value, value) if isinstance(value, str) else value

    def _apply_mock(s_row: dict) -> None:
        s_row["output"] = parsed_mock
        s_row["status"] = "success"
        s_row["error"] = ""
        s_row["output_preview"] = preview_of(parsed_mock, 140)
        s_row["meta"] = {**(s_row.get("meta") or {}), "mocked": True}

    # 锚点 Span 按分叉策略重算（离线推演，显式标记 simulated）
    ns = dict(anchor)
    nid = new_span_id()
    ns["span_id"] = nid
    ns["trace_id"] = new_tid
    ns["parent_id"] = id_map.get(anchor.get("parent_id") or "") or None
    ns["start_ms"] = int(anchor["start_ms"]) + offset
    if ns.get("end_ms") is not None:
        ns["end_ms"] = int(ns["end_ms"]) + offset
    ns["meta"] = {**(anchor.get("meta") or {}), "simulated": True, "fork_mode": mode,
                  "original_span_id": anchor["span_id"]}
    ns.pop("_input_prep", None)
    ns.pop("_output_prep", None)
    ns["thumb"] = None
    ns["annotation"] = ""

    if mode == "prompt":
        parsed_val = _parse_json(value, value) if isinstance(value, str) else value
        orig_input = anchor.get("input")
        if isinstance(orig_input, dict) and isinstance(orig_input.get("messages"), list):
            msgs = [dict(m) for m in orig_input["messages"]]
            for i in range(len(msgs) - 1, -1, -1):
                if msgs[i].get("role") == "user":
                    msgs[i] = {**msgs[i], "content": parsed_val}
                    break
            else:
                msgs.append({"role": "user", "content": parsed_val})
            ns["input"] = {**orig_input, "messages": msgs}
        else:
            ns["input"] = parsed_val
        ns["input_preview"] = preview_of(ns["input"], 140)
        ns["output"] = {
            "fork_simulation": True,
            "note": "已应用修订后的输入；真实模型重跑请用「在对话中以此分叉启动新任务」",
            "simulated_output": anchor.get("output"),
        }
    elif anchor["span_id"] == mock_target_old_id:
        _apply_mock(ns)
    copied.append(ns)

    # 下游 Span：保留录制到的后续步骤但显式打上 fork_downstream 标记，便于对照阅读
    for s in seq_spans:
        if s.get("seq", 0) <= anchor.get("seq", 0):
            continue
        ds = dict(s)
        old_id = s["span_id"]
        did = new_span_id()
        id_map[old_id] = did
        ds["span_id"] = did
        ds["trace_id"] = new_tid
        ds["parent_id"] = id_map.get(s.get("parent_id") or "") or None
        ds["start_ms"] = int(s["start_ms"]) + offset
        if ds.get("end_ms") is not None:
            ds["end_ms"] = int(ds["end_ms"]) + offset
        ds["meta"] = {**(s.get("meta") or {}), "fork_downstream": True, "simulated": True}
        ds["thumb"] = None
        ds["annotation"] = ""
        ds.pop("_input_prep", None)
        ds.pop("_output_prep", None)
        if old_id == mock_target_old_id:
            _apply_mock(ds)
        copied.append(ds)

    last_end = max((int(s.get("end_ms") or (int(s["start_ms"]) + int(s.get("duration_ms") or 0)))
                    for s in copied), default=now)
    end_ms = max(now, last_end)
    trace_row = {
        "trace_id": new_tid,
        "conversation_id": src_trace.get("conversation_id", ""),
        "goal": src_trace.get("goal", ""),
        "status": src_trace.get("status") if src_trace.get("status") in ("failed", "max_reached", "human_help") else "success",
        "model": src_trace.get("model", ""),
        "agent_version": "trace-fork-sim",
        "permission_mode": src_trace.get("permission_mode", ""),
        "environment": src_trace.get("environment", ""),
        "tags": list(dict.fromkeys([*(src_trace.get("tags") or []), "fork", "离线推演"])),
        # 离线推演未真实调用模型、未执行命令：新消耗 token 与成本如实记 0（原始数值保留在 span 字段供对照）
        "tokens_in": 0,
        "tokens_out": 0,
        "tokens_reasoning": 0,
        "cost_usd": 0.0,
        "duration_ms": end_ms - now,
        "span_count": len(copied),
        "tool_count": sum(1 for s in copied if s.get("span_type") == "tool"),
        "tool_fail_count": sum(1 for s in copied if s.get("span_type") == "tool" and s.get("status") == "failed"),
        "llm_count": sum(1 for s in copied if s.get("span_type") == "llm"),
        "dropped_events": 0,
        "score": None, "feedback": "",
        "final_output": f"从 {src_trace.get('trace_id')} 的 {anchor.get('name')} 分叉（{mode} 模式离线推演）",
        "error": "", "forked_from": trace_id, "fork_span_id": anchor_span_id,
        "start_ms": now, "end_ms": end_ms,
        "created_at": store._iso_now(), "updated_at": store._iso_now(),
    }
    db_spans: list[dict] = []
    blob_map: dict[str, tuple[str, int]] = {}
    for s in copied:
        s.pop("_input_prep", None)
        s.pop("_output_prep", None)
        db_row, extra_blobs = store.span_to_storage(s)
        db_spans.append(db_row)
        blob_map.update(extra_blobs)

    store.apply_batch([trace_row], db_spans, [], blob_map)
    ev = {
        "trace_id": new_tid, "span_id": nid, "ts_ms": now, "event_type": "fork",
        "text": f"离线分叉推演（mode={mode}，复用前 {reused_count} 个 Span 的录制结果，未执行真实命令/未调模型）",
        "payload": {"forked_from": trace_id, "anchor_span_id": anchor_span_id, "mode": mode, "value": value},
    }
    store.apply_batch([], [], [ev], {})
    return {
        "trace_id": new_tid, "forked_from": trace_id, "anchor_span_id": anchor_span_id,
        "mode": mode, "reused_count": reused_count, "total_spans": len(copied),
    }


__all__ = [
    "get_trace_bundle", "get_span_detail", "list_traces_page", "diff_between",
    "execute_fork", "build_span_tree",
]
