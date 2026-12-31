"""自动重规划提案独立存储域（不改 database.py schema，不进迁移链）。

口径单一：本表只记录「引擎因目标受阻自动生成的修订计划提案」审计与 diff；
计划本身的生命周期与批准仍在 `goal_plan_store`（新计划恒 awaiting_approval，
批准只走 routes/goal_plan.py 且 approved_by='user'）。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any

import db._conn as _conn_mod
from db._conn import _get_conn
from db._util import _new_id, _now

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS goal_replan_proposals (
    id              TEXT PRIMARY KEY,
    goal_id         TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    old_plan_id     TEXT NOT NULL,
    new_plan_id     TEXT NOT NULL,
    reason          TEXT NOT NULL DEFAULT '',
    diff_json       TEXT NOT NULL DEFAULT '{}',
    replan_seq      INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    UNIQUE(goal_id, old_plan_id)
);
CREATE INDEX IF NOT EXISTS ix_goal_replan_proposals_conv
    ON goal_replan_proposals(conversation_id);
CREATE INDEX IF NOT EXISTS ix_goal_replan_proposals_goal_created
    ON goal_replan_proposals(goal_id, created_at);
CREATE TABLE IF NOT EXISTS goal_replan_quota_grants (
    goal_id     TEXT PRIMARY KEY,
    granted_at  INTEGER NOT NULL DEFAULT 0,
    bonus       INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL
);
"""

# created_at 列存的是 db._util._now() 的 UTC 字符串（YYYY-MM-DD HH:MM:SS），
# 所有窗口比较统一先把 epoch 秒转成同格式 UTC 字符串再做字典序比较。
_TS_FMT = "%Y-%m-%d %H:%M:%S"


def _utc_str(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime(_TS_FMT)

_ensured_paths: set[str] = set()
_lock = threading.Lock()


def ensure_tables() -> None:
    key = str(getattr(_conn_mod, "_db_path", ""))
    if key in _ensured_paths:
        return
    with _lock:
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
    with _lock:
        _ensured_paths.clear()


def _row_to_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    try:
        d["diff"] = json.loads(d.pop("diff_json") or "{}")
    except (ValueError, TypeError):
        d["diff"] = {}
    return d


def create_proposal(
    *, goal_id: str, conversation_id: str, old_plan_id: str, new_plan_id: str,
    reason: str, diff: dict[str, Any], replan_seq: int,
) -> dict[str, Any] | None:
    """落一条提案；(goal_id, old_plan_id) 唯一约束防同一旧计划重复提案。"""
    if not goal_id or not old_plan_id or not new_plan_id:
        return None
    ensure_tables()
    pid = _new_id()
    conn = _get_conn()
    try:
        try:
            conn.execute(
                "INSERT INTO goal_replan_proposals"
                " (id, goal_id, conversation_id, old_plan_id, new_plan_id,"
                "  reason, diff_json, replan_seq, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, goal_id, conversation_id, old_plan_id, new_plan_id,
                 str(reason or "")[:500], json.dumps(diff, ensure_ascii=False),
                 max(1, int(replan_seq)), _now()),
            )
            conn.commit()
        except sqlite3.IntegrityError as e:
            logger.warning("[goal_replan] 提案唯一约束冲突 old_plan=%s: %s", old_plan_id, e)
            return None
    finally:
        conn.close()
    row = get_proposal(pid)
    return row


def get_proposal(proposal_id: str) -> dict[str, Any] | None:
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_replan_proposals WHERE id = ?", (proposal_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_dict(row) if row else None


def list_for_goal(goal_id: str) -> list[dict[str, Any]]:
    ensure_tables()
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM goal_replan_proposals WHERE goal_id = ?"
            " ORDER BY replan_seq DESC, rowid DESC", (goal_id,),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_dict(r) for r in rows]


def count_auto_proposals(goal_id: str) -> int:
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM goal_replan_proposals WHERE goal_id = ?",
            (goal_id,),
        ).fetchone()
    finally:
        conn.close()
    return int(row["n"]) if row else 0


def count_since(goal_id: str, since_ts: int, *, exclusive_after: bool = False) -> int:
    """统计 `since_ts`（epoch 秒，UTC）之后的提案数；exclusive_after=True 用严格大于。

    手动授予额度时设 exclusive_after=True，避免「点击恢复同一秒内刚产生的旧提案」
    又立刻占掉新窗口的第一个名额。
    """
    ensure_tables()
    op = ">" if exclusive_after else ">="
    cutoff = _utc_str(since_ts)
    conn = _get_conn()
    try:
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM goal_replan_proposals"
            f" WHERE goal_id = ? AND created_at {op} ?",
            (goal_id, cutoff),
        ).fetchone()
    finally:
        conn.close()
    return int(row["n"]) if row else 0


def get_grant(goal_id: str) -> dict[str, Any] | None:
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT goal_id, granted_at, bonus FROM goal_replan_quota_grants WHERE goal_id = ?",
            (goal_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def record_grant(
    goal_id: str, *, bonus_increment: int = 0,
    reset_window: bool = True, now_ts: int | None = None,
) -> dict[str, Any]:
    """记录一次人工恢复宽限：重置窗口起点（可选）并累加终身额度 bonus；不删历史提案审计。"""
    if not goal_id:
        raise ValueError("goal_id 不能为空")
    ensure_tables()
    now_i = int(time.time()) if now_ts is None else int(now_ts)
    inc = max(0, int(bonus_increment))
    granted = now_i if reset_window else 0
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT INTO goal_replan_quota_grants"
            " (goal_id, granted_at, bonus, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(goal_id) DO UPDATE SET"
            " granted_at = CASE WHEN ? THEN excluded.granted_at"
            "                   ELSE goal_replan_quota_grants.granted_at END,"
            " bonus = goal_replan_quota_grants.bonus + excluded.bonus,"
            " updated_at = excluded.updated_at",
            (goal_id, granted, inc, _now(), int(bool(reset_window))),
        )
        conn.commit()
    finally:
        conn.close()
    return get_grant(goal_id) or {"goal_id": goal_id, "granted_at": granted, "bonus": inc}


def get_by_new_plan(new_plan_id: str) -> dict[str, Any] | None:
    """按新计划 id 反查自动提案（编辑/批准后重算 diff 用）。"""
    if not new_plan_id:
        return None
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_replan_proposals WHERE new_plan_id = ?"
            " ORDER BY rowid DESC LIMIT 1", (new_plan_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_dict(row) if row else None


def update_diff(proposal_id: str, diff: dict[str, Any]) -> bool:
    """覆盖提案审计行的 diff（仅 diff_json，不改提案状态与配额计数）。"""
    if not proposal_id:
        return False
    ensure_tables()
    conn = _get_conn()
    try:
        cur = conn.execute(
            "UPDATE goal_replan_proposals SET diff_json = ? WHERE id = ?",
            (json.dumps(diff, ensure_ascii=False), proposal_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def latest_for_conversation(conversation_id: str) -> dict[str, Any] | None:
    """取会话最近一次自动提案（供 GET /goal-plan/state 附带，前端据此渲染 diff 横幅）。"""
    if not conversation_id:
        return None
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_replan_proposals WHERE conversation_id = ?"
            " ORDER BY rowid DESC LIMIT 1", (conversation_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_dict(row) if row else None
