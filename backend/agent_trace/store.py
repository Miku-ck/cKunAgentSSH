"""轨迹独立存储域 — trace_runs / trace_spans / trace_events / trace_blobs 四表。

工程约定（与 db/goal_plan_store.py 同款）：
- 幂等建表，不进 database.py 的 _SCHEMA_VERSION 迁移链，database.py 零改动；
- 连接复用 db._conn._get_conn()（同库 WAL、线程本地池化连接）；
- SQL 全部静态字面量，参数一律绑定；不拼 SQL；
- 全部同步函数（调用方自行 to_thread 或经采集器后台线程执行）；
- score / feedback / thumb / annotation 属人工标注，普通 upsert 的 DO UPDATE
  刻意不覆盖这些列（避免后台异步刷盘把刚写的人工标注冲掉）。
"""
from __future__ import annotations

import copy
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any

import db._conn as _conn_mod
from db._conn import _get_conn

logger = logging.getLogger(__name__)

__all__ = [
    "ensure_tables", "apply_batch", "get_trace", "list_traces", "count_traces",
    "get_spans", "get_span", "get_blobs", "list_events", "update_trace_feedback",
    "update_span_annotation", "mark_interrupted_on_startup", "prune_traces",
    "trace_ids_for_conversation", "delete_traces_by_conversation",
    "delete_conversation_traces", "conversation_titles", "_reset_memo_for_tests",
]

_DDL = """
CREATE TABLE IF NOT EXISTS trace_runs (
    trace_id          TEXT PRIMARY KEY,
    conversation_id   TEXT NOT NULL DEFAULT '',
    goal              TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'running',
    model             TEXT NOT NULL DEFAULT '',
    agent_version     TEXT NOT NULL DEFAULT '',
    permission_mode   TEXT NOT NULL DEFAULT '',
    environment       TEXT NOT NULL DEFAULT '',
    tags_json         TEXT NOT NULL DEFAULT '[]',
    tokens_in         INTEGER NOT NULL DEFAULT 0,
    tokens_out        INTEGER NOT NULL DEFAULT 0,
    tokens_reasoning  INTEGER NOT NULL DEFAULT 0,
    cost_usd          REAL NOT NULL DEFAULT 0,
    duration_ms       INTEGER NOT NULL DEFAULT 0,
    span_count        INTEGER NOT NULL DEFAULT 0,
    tool_count        INTEGER NOT NULL DEFAULT 0,
    tool_fail_count   INTEGER NOT NULL DEFAULT 0,
    llm_count         INTEGER NOT NULL DEFAULT 0,
    dropped_events    INTEGER NOT NULL DEFAULT 0,
    score             REAL,
    feedback          TEXT NOT NULL DEFAULT '',
    final_output      TEXT NOT NULL DEFAULT '',
    error             TEXT NOT NULL DEFAULT '',
    forked_from       TEXT NOT NULL DEFAULT '',
    fork_span_id      TEXT NOT NULL DEFAULT '',
    start_ms          INTEGER NOT NULL,
    end_ms            INTEGER,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trace_runs_start ON trace_runs(start_ms DESC, trace_id DESC);
CREATE INDEX IF NOT EXISTS ix_trace_runs_status ON trace_runs(status, start_ms DESC);
CREATE INDEX IF NOT EXISTS ix_trace_runs_conv ON trace_runs(conversation_id, start_ms DESC);

CREATE TABLE IF NOT EXISTS trace_spans (
    span_id           TEXT PRIMARY KEY,
    trace_id          TEXT NOT NULL,
    parent_id         TEXT,
    seq               INTEGER NOT NULL,
    span_type         TEXT NOT NULL,
    name              TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'running',
    start_ms          INTEGER NOT NULL,
    end_ms            INTEGER,
    duration_ms       INTEGER NOT NULL DEFAULT 0,
    model             TEXT NOT NULL DEFAULT '',
    tokens_in         INTEGER NOT NULL DEFAULT 0,
    tokens_out        INTEGER NOT NULL DEFAULT 0,
    tokens_reasoning  INTEGER NOT NULL DEFAULT 0,
    cost_usd          REAL NOT NULL DEFAULT 0,
    input_json        TEXT,
    input_blob        TEXT NOT NULL DEFAULT '',
    input_preview     TEXT NOT NULL DEFAULT '',
    output_json       TEXT,
    output_blob       TEXT NOT NULL DEFAULT '',
    output_preview    TEXT NOT NULL DEFAULT '',
    error             TEXT NOT NULL DEFAULT '',
    state_diff_json   TEXT NOT NULL DEFAULT '[]',
    meta_json         TEXT NOT NULL DEFAULT '{}',
    thumb             TEXT,
    annotation        TEXT NOT NULL DEFAULT '',
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_trace_spans_trace ON trace_spans(trace_id, seq);
CREATE INDEX IF NOT EXISTS ix_trace_spans_parent ON trace_spans(trace_id, parent_id);

CREATE TABLE IF NOT EXISTS trace_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id    TEXT NOT NULL,
    span_id     TEXT NOT NULL DEFAULT '',
    ts_ms       INTEGER NOT NULL,
    event_type  TEXT NOT NULL DEFAULT 'log',
    text        TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_trace_events_trace ON trace_events(trace_id, id);
CREATE INDEX IF NOT EXISTS ix_trace_events_span ON trace_events(span_id, id);

CREATE TABLE IF NOT EXISTS trace_blobs (
    hash       TEXT PRIMARY KEY,
    content    TEXT NOT NULL,
    byte_size  INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""

_TRACE_COLS = (
    "trace_id", "conversation_id", "goal", "status", "model", "agent_version",
    "permission_mode", "environment", "tags_json", "tokens_in", "tokens_out",
    "tokens_reasoning", "cost_usd", "duration_ms", "span_count", "tool_count",
    "tool_fail_count", "llm_count", "dropped_events", "score", "feedback",
    "final_output", "error", "forked_from", "fork_span_id", "start_ms", "end_ms",
    "created_at", "updated_at",
)
_TRACE_UPDATE_EXCLUDED = {"trace_id", "score", "feedback", "created_at"}

_SPAN_COLS = (
    "span_id", "trace_id", "parent_id", "seq", "span_type", "name", "status",
    "start_ms", "end_ms", "duration_ms", "model", "tokens_in", "tokens_out",
    "tokens_reasoning", "cost_usd", "input_json", "input_blob", "input_preview",
    "output_json", "output_blob", "output_preview", "error", "state_diff_json",
    "meta_json", "thumb", "annotation", "updated_at",
)
_SPAN_UPDATE_EXCLUDED = {"span_id", "trace_id", "seq", "thumb", "annotation", "start_ms"}

_TRACE_UPSERT_SQL = (
    f"INSERT INTO trace_runs ({', '.join(_TRACE_COLS)}) "
    f"VALUES ({', '.join('?' for _ in _TRACE_COLS)}) "
    f"ON CONFLICT(trace_id) DO UPDATE SET "
    + ", ".join(f"{c}=excluded.{c}" for c in _TRACE_COLS if c not in _TRACE_UPDATE_EXCLUDED)
)

_SPAN_UPSERT_SQL = (
    f"INSERT INTO trace_spans ({', '.join(_SPAN_COLS)}) "
    f"VALUES ({', '.join('?' for _ in _SPAN_COLS)}) "
    f"ON CONFLICT(span_id) DO UPDATE SET "
    + ", ".join(f"{c}=excluded.{c}" for c in _SPAN_COLS if c not in _SPAN_UPDATE_EXCLUDED)
)

_BLOB_INSERT_SQL = (
    "INSERT OR IGNORE INTO trace_blobs (hash, content, byte_size, created_at) "
    "VALUES (?, ?, ?, ?)"
)

_EVENT_INSERT_SQL = (
    "INSERT INTO trace_events (trace_id, span_id, ts_ms, event_type, text, payload_json) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)

_UNSET = object()
_ensured_paths: set[str] = set()
_ensure_lock = threading.Lock()


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def ensure_tables() -> None:
    key = str(getattr(_conn_mod, "_db_path", ""))
    if not key:
        raise RuntimeError("db 连接池未初始化，无法建 trace_* 表")
    if key in _ensured_paths:
        return
    with _ensure_lock:
        if key in _ensured_paths:
            return
        conn = _get_conn()
        try:
            conn.executescript(_DDL)
            conn.commit()
        finally:
            conn.close()
        _ensured_paths.add(key)


def _reset_memo_for_tests() -> None:
    with _ensure_lock:
        _ensured_paths.clear()


def _run(fn):
    """在线程本地池连接上执行 fn(conn)；遇到测试切库遗留的已关闭连接自动重建一次。"""
    ensure_tables()
    conn = _get_conn()
    try:
        return fn(conn)
    except sqlite3.ProgrammingError as e:
        if "closed" not in str(e).lower():
            raise
        tl = getattr(_conn_mod, "_thread_local", None)
        if tl is not None and hasattr(tl, "conn"):
            tl.conn = None
        conn2 = _get_conn()
        try:
            return fn(conn2)
        finally:
            conn2.close()
    finally:
        conn.close()


def _j(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default


def _trace_from_row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    d["tags"] = _j(d.pop("tags_json", "[]"), [])
    return d


def _span_from_row(d: dict, blobs: dict[str, str], resolve: bool) -> dict:
    out = dict(d)
    out["state_diff"] = _j(out.pop("state_diff_json", "[]"), [])
    out["meta"] = _j(out.pop("meta_json", "{}"), {})
    inp_ref = out.pop("input_blob", "") or ""
    out_ref = out.pop("output_blob", "") or ""
    out["input_blob_hash"] = inp_ref
    out["output_blob_hash"] = out_ref
    in_json = out.pop("input_json", None)
    out_json = out.pop("output_json", None)
    if in_json is not None:
        out["input"] = _j(in_json, in_json)
    elif resolve and inp_ref and inp_ref in blobs:
        out["input"] = _j(blobs[inp_ref], blobs[inp_ref])
    else:
        out["input"] = None if inp_ref else _j(in_json, None)
    if out_json is not None:
        out["output"] = _j(out_json, out_json)
    elif resolve and out_ref and out_ref in blobs:
        out["output"] = _j(blobs[out_ref], blobs[out_ref])
    else:
        out["output"] = None if out_ref else _j(out_json, None)
    return out


_TRACE_TEXT_COLS = (
    "conversation_id", "goal", "status", "model", "agent_version", "permission_mode",
    "environment", "feedback", "final_output", "error", "forked_from", "fork_span_id",
)
_TRACE_NUM_COLS = (
    "tokens_in", "tokens_out", "tokens_reasoning", "cost_usd", "duration_ms",
    "span_count", "tool_count", "tool_fail_count", "llm_count", "dropped_events",
)
_SPAN_TEXT_COLS = (
    "model", "input_blob", "input_preview", "output_blob", "output_preview", "error", "annotation",
)
_SPAN_NUM_COLS = (
    "duration_ms", "tokens_in", "tokens_out", "tokens_reasoning", "cost_usd",
)


def _trace_tuple(row: dict) -> tuple:
    r = dict(row)
    r.setdefault("tags_json", json.dumps(row.get("tags", []), ensure_ascii=False))
    r.setdefault("created_at", _iso_now())
    r["updated_at"] = _iso_now()
    for k in _TRACE_TEXT_COLS:
        if r.get(k) is None:
            r[k] = "running" if k == "status" else ""
    for k in _TRACE_NUM_COLS:
        if r.get(k) is None:
            r[k] = 0
    for k in ("goal", "final_output", "error"):
        v = r.get(k)
        if v is not None and len(str(v)) > 65536:
            r[k] = str(v)[:65536] + "\n…[truncated]"
    return tuple(r.get(c) for c in _TRACE_COLS)


def _span_tuple(row: dict) -> tuple:
    r = dict(row)
    r["updated_at"] = _iso_now()
    r["state_diff_json"] = json.dumps(r.get("state_diff") or [], ensure_ascii=False, default=str)
    r["meta_json"] = json.dumps(r.get("meta") or {}, ensure_ascii=False, default=str)
    for k in _SPAN_TEXT_COLS:
        if r.get(k) is None:
            r[k] = ""
    for k in _SPAN_NUM_COLS:
        if r.get(k) is None:
            r[k] = 0
    for k in ("status",):
        if r.get(k) is None:
            r[k] = "running"
    return tuple(r.get(c) for c in _SPAN_COLS)


def span_to_storage(s: dict) -> tuple[dict, dict[str, tuple[str, int]]]:
    """把规范 Span（Python input/output/meta/state_diff）转为 DB 行 + 待写 blobs。

    大输入只在 span 创建时 prepare 一次并缓存在 ``_input_prep``，重复 upsert 不重复算 sha256。
    """
    from .redact import prepare_payload

    ip = s.get("_input_prep")
    if ip is None:
        ip = prepare_payload(s.get("input"))
        s["_input_prep"] = ip
    op = s.get("_output_prep")
    if op is None:
        op = prepare_payload(s.get("output"))
        s["_output_prep"] = op

    blobs: dict[str, tuple[str, int]] = {}
    row: dict = {}
    for k in _SPAN_COLS:
        row[k] = s.get(k)
    row["input_json"] = ip["inline"] or None
    row["input_blob"] = ip["blob"]
    row["input_preview"] = ip["preview"]
    row["output_json"] = op["inline"] or None
    row["output_blob"] = op["blob"]
    row["output_preview"] = op["preview"]
    row["state_diff"] = s.get("state_diff") or []
    row["meta"] = s.get("meta") or {}
    for p in (ip, op):
        if p["blob"] and "blob_content" in p:
            blobs[p["blob"]] = (p["blob_content"], p["blob_bytes"])
    return row, blobs


def apply_batch(trace_rows: list[dict], span_rows: list[dict],
                event_rows: list[dict], blobs: dict[str, tuple[str, int]]) -> None:
    """单连接、单事务批量落盘（一次提交覆盖一批 trace/span/event/blob）。"""
    if not (trace_rows or span_rows or event_rows or blobs):
        return

    def work(conn) -> None:
        try:
            if blobs:
                now = _iso_now()
                conn.executemany(_BLOB_INSERT_SQL, [
                    (h, content, size, now) for h, (content, size) in blobs.items()
                ])
            if trace_rows:
                conn.executemany(_TRACE_UPSERT_SQL, [_trace_tuple(r) for r in trace_rows])
            if span_rows:
                conn.executemany(_SPAN_UPSERT_SQL, [_span_tuple(r) for r in span_rows])
            if event_rows:
                conn.executemany(_EVENT_INSERT_SQL, [
                    (
                        e.get("trace_id", ""), e.get("span_id", "") or "",
                        int(e.get("ts_ms") or 0), e.get("event_type", "log"),
                        str(e.get("text", ""))[:4000],
                        e.get("payload_json") if isinstance(e.get("payload_json"), str)
                        else json.dumps(e.get("payload", {}), ensure_ascii=False, default=str),
                    )
                    for e in event_rows
                ])
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    _run(work)


def hydrate_local_span(row: dict) -> dict:
    """把内存规范 Span 深拷贝成干净的 API dict（去掉私有缓存，调用方改动不回写镜像）。"""
    out = {k: copy.deepcopy(v) for k, v in row.items() if not k.startswith("_")}
    out.setdefault("meta", {})
    out.setdefault("state_diff", [])
    return out


def get_trace(trace_id: str) -> dict | None:
    return _run(lambda conn: _trace_from_row(conn.execute(
        "SELECT * FROM trace_runs WHERE trace_id = ?", (trace_id,)
    ).fetchone()))


def _filters(status: str | None, q: str | None) -> tuple[str, list]:
    conds: list[str] = []
    params: list = []
    if status:
        conds.append("status = ?")
        params.append(status)
    if q and q.strip():
        like = f"%{q.strip()}%"
        conds.append("(goal LIKE ? OR trace_id LIKE ? OR model LIKE ? OR final_output LIKE ?)")
        params.extend([like, like, like, like])
    return (" WHERE " + " AND ".join(conds)) if conds else "", params


def list_traces(status: str | None = None, q: str | None = None,
                limit: int = 50, offset: int = 0) -> list[dict]:
    where, params = _filters(status, q)
    sql = f"SELECT * FROM trace_runs{where} ORDER BY start_ms DESC, trace_id DESC LIMIT ? OFFSET ?"
    rows = _run(lambda conn: conn.execute(sql, [*params, limit, offset]).fetchall())
    return [_trace_from_row(r) for r in rows]


def conversation_titles() -> dict[str, str]:
    """返回现存会话 id -> title 映射（供轨迹列表按会话聚合展示与历史对话同名标题）。"""
    rows = _run(lambda conn: conn.execute("SELECT id, title FROM conversations").fetchall())
    return {str(r["id"]): str(r["title"] or "") for r in rows}


def count_traces(status: str | None = None, q: str | None = None) -> int:
    where, params = _filters(status, q)
    return _run(lambda conn: int(conn.execute(
        f"SELECT COUNT(*) FROM trace_runs{where}", params
    ).fetchone()[0]))


def _load_blobs(conn, hashes: list[str]) -> dict[str, str]:
    uniq = sorted({h for h in hashes if h})
    out: dict[str, str] = {}
    for i in range(0, len(uniq), 500):
        chunk = uniq[i:i + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(
            f"SELECT hash, content FROM trace_blobs WHERE hash IN ({ph})", chunk
        ).fetchall():
            out[r["hash"]] = r["content"]
    return out


def get_blobs(hashes: list[str]) -> dict[str, str]:
    """按需批量读取指定 hash 的大对象原文（调用方自行 JSON 解析）。"""
    uniq = sorted({h for h in hashes if h})
    if not uniq:
        return {}
    return _run(lambda conn: _load_blobs(conn, uniq))


def get_spans(trace_id: str, resolve: bool = True) -> list[dict]:
    def work(conn):
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM trace_spans WHERE trace_id = ? ORDER BY seq, start_ms", (trace_id,)
        ).fetchall()]
        hashes = [r.get("input_blob") for r in rows] + [r.get("output_blob") for r in rows]
        blobs = _load_blobs(conn, hashes) if resolve else {}
        return [_span_from_row(r, blobs, resolve) for r in rows]
    return _run(work)


def max_span_seq(trace_id: str) -> int:
    """续跑（resume）场景初始化 seq 起点，避免与挂起前已落盘 Span 的序号重叠。"""
    return int(_run(lambda conn: conn.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM trace_spans WHERE trace_id = ?", (trace_id,)
    ).fetchone()[0]))


def get_span(trace_id: str, span_id: str) -> dict | None:
    def work(conn):
        r = conn.execute(
            "SELECT * FROM trace_spans WHERE trace_id = ? AND span_id = ?", (trace_id, span_id)
        ).fetchone()
        if r is None:
            return None
        d = dict(r)
        blobs = _load_blobs(conn, [d.get("input_blob"), d.get("output_blob")])
        return _span_from_row(d, blobs, True)
    return _run(work)


def list_events(trace_id: str, span_id: str | None = None, limit: int = 500) -> list[dict]:
    def work(conn):
        if span_id is not None:
            rows = conn.execute(
                "SELECT * FROM trace_events WHERE trace_id = ? AND span_id = ? ORDER BY id DESC LIMIT ?",
                (trace_id, span_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM trace_events WHERE trace_id = ? ORDER BY id LIMIT ?",
                (trace_id, limit),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = _j(d.pop("payload_json", "{}"), {})
            out.append(d)
        return out
    return _run(work)


def update_trace_feedback(trace_id: str, score: Any = _UNSET, feedback: Any = _UNSET) -> bool:
    sets: list[str] = ["updated_at = ?"]
    params: list = [_iso_now()]
    if score is not _UNSET:
        sets.append("score = ?")
        params.append(score)
    if feedback is not _UNSET:
        sets.append("feedback = ?")
        params.append(feedback or "")
    params.append(trace_id)

    def work(conn):
        cur = conn.execute(
            f"UPDATE trace_runs SET {', '.join(sets)} WHERE trace_id = ?", params
        )
        conn.commit()
        return cur.rowcount > 0
    return _run(work)


def update_span_annotation(trace_id: str, span_id: str, thumb: Any = _UNSET,
                           annotation: Any = _UNSET) -> bool:
    sets: list[str] = ["updated_at = ?"]
    params: list = [_iso_now()]
    if thumb is not _UNSET:
        sets.append("thumb = ?")
        params.append(thumb)
    if annotation is not _UNSET:
        sets.append("annotation = ?")
        params.append(str(annotation or "")[:2000])
    params.extend([trace_id, span_id])

    def work(conn):
        cur = conn.execute(
            f"UPDATE trace_spans SET {', '.join(sets)} WHERE trace_id = ? AND span_id = ?", params
        )
        conn.commit()
        return cur.rowcount > 0
    return _run(work)


def mark_interrupted_on_startup() -> dict[str, int]:
    """启动对账：进程重启后仍滞留 running 的轨迹与 Span 标 interrupted。

    刻意不动 waiting_confirmation（等用户审批/澄清的挂起 run 有 checkpoint，会恢复）。
    """
    def work(conn):
        ts = int(time.time() * 1000)
        iso = _iso_now()
        s_cur = conn.execute(
            "UPDATE trace_spans SET status = 'interrupted', end_ms = COALESCE(end_ms, ?), "
            "duration_ms = CASE WHEN duration_ms > 0 THEN duration_ms ELSE MAX(0, ? - start_ms) END, "
            "updated_at = ? WHERE status = 'running'",
            (ts, ts, iso),
        )
        t_cur = conn.execute(
            "UPDATE trace_runs SET status = 'interrupted', end_ms = COALESCE(end_ms, ?), "
            "duration_ms = CASE WHEN duration_ms > 0 THEN duration_ms ELSE MAX(0, ? - start_ms) END, "
            "updated_at = ? WHERE status = 'running'",
            (ts, ts, iso),
        )
        conn.commit()
        return {"spans": s_cur.rowcount, "traces": t_cur.rowcount}
    return _run(work)


def prune_traces(keep_last: int = 2000) -> int:
    """按 start_ms 保留最近 N 条轨迹，显式级联删除其 spans / events（不建外键）。"""
    def work(conn):
        rows = conn.execute(
            "SELECT trace_id FROM trace_runs ORDER BY start_ms DESC, trace_id DESC LIMIT -1 OFFSET ?",
            (keep_last,),
        ).fetchall()
        ids = [r[0] for r in rows]
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            ph = ",".join("?" for _ in chunk)
            conn.execute(f"DELETE FROM trace_events WHERE trace_id IN ({ph})", chunk)
            conn.execute(f"DELETE FROM trace_spans WHERE trace_id IN ({ph})", chunk)
            conn.execute(f"DELETE FROM trace_runs WHERE trace_id IN ({ph})", chunk)
        conn.commit()
        return len(ids)
    return _run(work)


def trace_ids_for_conversation(conversation_id: str) -> list[str]:
    if not conversation_id:
        return []
    return [r[0] for r in _run(lambda conn: conn.execute(
        "SELECT trace_id FROM trace_runs WHERE conversation_id = ?", (conversation_id,)
    ).fetchall())]


def delete_traces_by_conversation(conversation_id: str) -> list[str]:
    """删除某会话名下全部 trace_runs，显式级联 spans / events 及不再被引用的孤儿 blobs。

    trace_runs 独立建表（无外键），删 conversations 时不会自动级联到这里。
    返回被删的 trace_id 列表；空 conversation_id 直接早退，绝不触碰未关联会话的轨迹。
    """
    if not conversation_id:
        return []

    def work(conn):
        ids = [r[0] for r in conn.execute(
            "SELECT trace_id FROM trace_runs WHERE conversation_id = ?", (conversation_id,)
        ).fetchall()]
        if not ids:
            return []
        candidate_hashes: set[str] = set()
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"SELECT input_blob, output_blob FROM trace_spans WHERE trace_id IN ({ph})", chunk
            ).fetchall():
                if r[0]:
                    candidate_hashes.add(r[0])
                if r[1]:
                    candidate_hashes.add(r[1])
            conn.execute(f"DELETE FROM trace_events WHERE trace_id IN ({ph})", chunk)
            conn.execute(f"DELETE FROM trace_spans WHERE trace_id IN ({ph})", chunk)
            conn.execute(f"DELETE FROM trace_runs WHERE trace_id IN ({ph})", chunk)

        # trace_blobs 按内容 hash 寻址、可被其它 trace 共享：只删全表已无引用的候选 hash
        hashes = sorted(candidate_hashes)
        orphan_hashes: list[str] = []
        for i in range(0, len(hashes), 200):
            chunk = hashes[i:i + 200]
            ph = ",".join("?" for _ in chunk)
            orphan_hashes.extend(r[0] for r in conn.execute(
                f"SELECT hash FROM trace_blobs WHERE hash IN ({ph}) "
                "AND hash NOT IN (SELECT input_blob FROM trace_spans WHERE input_blob != '') "
                "AND hash NOT IN (SELECT output_blob FROM trace_spans WHERE output_blob != '')",
                chunk,
            ).fetchall())
        for i in range(0, len(orphan_hashes), 200):
            chunk = orphan_hashes[i:i + 200]
            ph = ",".join("?" for _ in chunk)
            conn.execute(f"DELETE FROM trace_blobs WHERE hash IN ({ph})", chunk)
        conn.commit()
        return ids
    return _run(work)


def delete_conversation_traces(conversation_id: str) -> dict[str, int]:
    """删除会话名下全部轨迹（DB 四表 + 采集器内存镜像 + 防复活墓碑）。

    先立墓碑并清采集器内存（与在途落盘批次互斥），再删 DB 四表，顺序不可颠倒：
    反过来若先删 DB 再立墓碑，窗口期内的后台 flush 会把刚删的行重新写回。
    """
    cid = str(conversation_id or "").strip()
    if not cid:
        return {"deleted_traces": 0}
    from .collector import get_collector  # 局部导入避免循环依赖（collector 顶层引用 store）
    db_ids = trace_ids_for_conversation(cid)
    get_collector().purge_conversation(cid, db_ids)
    deleted_ids = delete_traces_by_conversation(cid)
    return {"deleted_traces": len(set(db_ids) | set(deleted_ids))}
