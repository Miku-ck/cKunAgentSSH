"""统一动态计划存储 — goal_plan_plans / goal_plan_steps 两表（一等公民）。

Plan 兼作工作记忆：全系统一份持久化 Plan，模型经 plan_write / plan_step 维护，
用户经 routes/goal_plan.py 批准 / 编辑 / 放弃。Goal 三表中的 goal 表归
``db/goal_plan_store.py`` 管理；本模块不 import goal_plan_store（由对方 re-export，
避免循环依赖），``goal_plan_store.ensure_tables()`` 会同时调本模块建表。

状态口径（与 goal_plan_fsm / 前端 goal-plan-core 同源）：
- plan.status 新写入只用 awaiting_approval | active | completed | abandoned；
  旧状态 draft/superseded 在建表归一化为 abandoned，approved 归一化为 active；
- 同会话至多一个占用活动名额的 plan（条件唯一索引）；
- step.status ∈ pending | in_progress | completed | blocked | skipped；
- 全部同步函数（调用方自行 asyncio.to_thread 或在线程内调用）。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from typing import Any

import db._conn as _conn_mod
from db._conn import _get_conn
from db._util import _new_id, _now

logger = logging.getLogger(__name__)

MAX_PLAN_STEPS = 30
MAX_STEP_TITLE_LEN = 120
MAX_STEP_DETAIL_LEN = 1000
MAX_STEP_ACTIVITY = 20

PLAN_ACTIVE_STATUSES = ("awaiting_approval", "approved", "active")
TERMINAL_STEP_STATUSES = ("completed", "skipped")

__all__ = [
    "MAX_PLAN_STEPS", "MAX_STEP_TITLE_LEN", "MAX_STEP_DETAIL_LEN", "MAX_STEP_ACTIVITY",
    "ensure_tables", "create_plan_with_steps", "get_active_plan", "get_latest_plan", "get_plan", "get_steps",
    "replace_plan_steps", "approve_plan", "supersede_plan", "abandon_plan",
    "compute_merged_steps", "apply_plan_write", "update_step_status", "advance_step",
    "append_step_activity", "get_snapshot", "get_last_superseded_steps", "empty_snapshot",
    "_reset_memo_for_tests",
]

_DDL = """
CREATE TABLE IF NOT EXISTS goal_plan_plans (
    plan_id           TEXT PRIMARY KEY,
    goal_id           TEXT NOT NULL DEFAULT '',
    conversation_id   TEXT NOT NULL,
    version           INTEGER NOT NULL DEFAULT 1,
    status            TEXT NOT NULL DEFAULT 'awaiting_approval',
    approved_by       TEXT NOT NULL DEFAULT '',
    approved_at       TEXT NOT NULL DEFAULT '',
    supersedes_plan_id TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_goal_plan_plans_conv
    ON goal_plan_plans(conversation_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_goal_plan_plans_active
    ON goal_plan_plans(conversation_id)
    WHERE status IN ('draft','awaiting_approval','approved','active');

CREATE TABLE IF NOT EXISTS goal_plan_steps (
    step_id        TEXT PRIMARY KEY,
    plan_id        TEXT NOT NULL,
    ordinal        INTEGER NOT NULL DEFAULT 0,
    title          TEXT NOT NULL DEFAULT '',
    detail         TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'pending',
    blocked_reason TEXT NOT NULL DEFAULT '',
    evidence       TEXT NOT NULL DEFAULT '',
    run_id         TEXT NOT NULL DEFAULT '',
    iteration      INTEGER NOT NULL DEFAULT 0,
    started_at     TEXT NOT NULL DEFAULT '',
    finished_at    TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL,
    activity_json  TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ix_goal_plan_steps_plan
    ON goal_plan_steps(plan_id);
"""

_ensured_paths: set[str] = set()
_ensure_lock = threading.Lock()


def ensure_tables() -> None:
    """幂等建表 + 补列 + 旧状态归一（同一路径只执行一次）。"""
    key = str(getattr(_conn_mod, "_db_path", ""))
    if key in _ensured_paths:
        return
    with _ensure_lock:
        if key in _ensured_paths:
            return
        conn = _get_conn()
        try:
            conn.executescript(_DDL)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(goal_plan_steps)")}
            if "activity_json" not in cols:
                conn.execute(
                    "ALTER TABLE goal_plan_steps"
                    " ADD COLUMN activity_json TEXT NOT NULL DEFAULT '[]'"
                )
            conn.execute(
                "UPDATE goal_plan_plans SET status = 'abandoned'"
                " WHERE status IN ('draft', 'superseded')"
            )
            conn.execute(
                "UPDATE goal_plan_plans SET status = 'active' WHERE status = 'approved'"
            )
            conn.commit()
        finally:
            conn.close()
        _ensured_paths.add(key)


def _reset_memo_for_tests() -> None:
    with _ensure_lock:
        _ensured_paths.clear()


def _load_json_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw if isinstance(raw, str) else (raw or "[]"))
    except Exception as e:  # 单条坏 activity_json 不拖垮快照读取
        logger.debug("[plan] activity_json 解析失败按空处理: %s", e)
        return []
    return value if isinstance(value, list) else []


def _row_to_plan(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "plan_id": row["plan_id"],
        "goal_id": row["goal_id"],
        "conversation_id": row["conversation_id"],
        "version": row["version"],
        "status": row["status"],
        "approved_by": row["approved_by"],
        "approved_at": row["approved_at"],
        "supersedes_plan_id": row["supersedes_plan_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_step(row: Any) -> dict[str, Any]:
    return {
        "step_id": row["step_id"],
        "plan_id": row["plan_id"],
        "ordinal": row["ordinal"],
        "title": row["title"],
        "detail": row["detail"],
        "status": row["status"],
        "blocked_reason": row["blocked_reason"],
        "evidence": row["evidence"],
        "run_id": row["run_id"],
        "iteration": row["iteration"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "updated_at": row["updated_at"],
        "activity": _load_json_list(row["activity_json"]),
    }


def _insert_step(conn: sqlite3.Connection, plan_id: str, ordinal: int, item: dict[str, Any],
                 now: str) -> None:
    conn.execute(
        "INSERT INTO goal_plan_steps"
        " (step_id, plan_id, ordinal, title, detail, status, blocked_reason, evidence,"
        "  run_id, iteration, started_at, finished_at, updated_at, activity_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item.get("step_id") or _new_id(), plan_id, ordinal,
            item["title"], item["detail"], item.get("status", "pending"),
            item.get("blocked_reason", ""), item.get("evidence", ""),
            item.get("run_id", ""), int(item.get("iteration") or 0),
            item.get("started_at", ""), item.get("finished_at", ""), now,
            json.dumps(item.get("activity") or [], ensure_ascii=False),
        ),
    )


def _clean_items(steps: list[dict[str, Any]], strict: bool) -> tuple[list[dict[str, str]], str]:
    normalized: list[dict[str, str]] = []
    for idx, raw in enumerate(steps or [], start=1):
        item = raw if isinstance(raw, dict) else {}
        title = str(item.get("title") or "").strip()
        detail = str(item.get("detail") or "").strip()
        if not title:
            if strict:
                return [], f"第 {idx} 步标题不能为空"
            continue
        if len(title) > MAX_STEP_TITLE_LEN:
            if strict:
                return [], f"第 {idx} 步标题超过 {MAX_STEP_TITLE_LEN} 字"
            title = title[:MAX_STEP_TITLE_LEN]
        if len(detail) > MAX_STEP_DETAIL_LEN:
            if strict:
                return [], f"第 {idx} 步说明超过 {MAX_STEP_DETAIL_LEN} 字"
            detail = detail[:MAX_STEP_DETAIL_LEN]
        normalized.append({"title": title, "detail": detail})
    if not normalized:
        return [], "计划至少需要一步"
    if len(normalized) > MAX_PLAN_STEPS:
        return [], f"计划步骤不能超过 {MAX_PLAN_STEPS} 步"
    return normalized, ""


def empty_snapshot() -> dict[str, Any]:
    return {
        "goal": None,
        "plan": None,
        "steps": [],
        "progress": {
            "total": 0, "pending": 0, "in_progress": 0,
            "completed": 0, "blocked": 0, "skipped": 0,
        },
    }


def create_plan_with_steps(conversation_id: str, goal_id: str,
                           steps: list[dict[str, Any]],
                           supersedes_plan_id: str = "",
                           status: str = "awaiting_approval",
                           approved_by: str = "") -> dict[str, Any] | None:
    """新建 plan（version = 会话内 max+1，status ∈ awaiting_approval|active）+ steps。"""
    if not conversation_id or status not in ("awaiting_approval", "active"):
        return None
    items, reason = _clean_items(steps, strict=False)
    if reason:
        return None
    ensure_tables()
    now = _now()
    plan_id = _new_id()
    approved_at = now if approved_by else ""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM goal_plan_plans"
            " WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        version = int(row["v"]) + 1
        conn.execute(
            "INSERT INTO goal_plan_plans"
            " (plan_id, goal_id, conversation_id, version, status,"
            "  approved_by, approved_at, supersedes_plan_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (plan_id, goal_id or "", conversation_id, version, status,
             approved_by or "", approved_at, supersedes_plan_id or "", now, now),
        )
        for ordinal, item in enumerate(items, start=1):
            _insert_step(conn, plan_id, ordinal, item, now)
        conn.commit()
    except sqlite3.IntegrityError as e:
        logger.warning("[plan] 会话 %s 已有活动 plan，拒绝重复创建: %s", conversation_id, e)
        return None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_plan(plan_id)


def get_active_plan(conversation_id: str) -> dict[str, Any] | None:
    """会话当前活动 plan（awaiting_approval/active 中最新一条，兼容旧 approved 查询）。"""
    if not conversation_id:
        return None
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_plans WHERE conversation_id = ?"
            " AND status IN ('awaiting_approval','approved','active')"
            " ORDER BY version DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_plan(row)


def get_latest_plan(conversation_id: str) -> dict[str, Any] | None:
    """快照展示用：最新一份未放弃计划（含已 completed 的计划，供展示完成卡）。"""
    if not conversation_id:
        return None
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_plans WHERE conversation_id = ?"
            " AND status IN ('awaiting_approval','approved','active','completed')"
            " ORDER BY version DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_plan(row)


def get_plan(plan_id: str) -> dict[str, Any] | None:
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
    finally:
        conn.close()
    return _row_to_plan(row)


def get_steps(plan_id: str) -> list[dict[str, Any]]:
    ensure_tables()
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM goal_plan_steps WHERE plan_id = ? ORDER BY ordinal",
            (plan_id,),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_step(row) for row in rows]


def replace_plan_steps(plan_id: str, steps: list[dict[str, Any]]
                       ) -> tuple[list[dict[str, Any]] | None, str]:
    """用户保存待批草稿步骤：整表替换，仅 awaiting_approval 且全 pending 可改。"""
    if not plan_id:
        return None, "plan_id 为空"
    normalized, reason = _clean_items(steps, strict=True)
    if reason:
        return None, reason
    ensure_tables()
    now = _now()
    conn = _get_conn()
    try:
        cur = conn.execute(
            "UPDATE goal_plan_plans SET updated_at = ?, version = version + 1"
            " WHERE plan_id = ? AND status = 'awaiting_approval'",
            (now, plan_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            return None, "计划不存在或已不在待批准状态（批准后不可再编辑）"
        started = conn.execute(
            "SELECT COUNT(*) AS n FROM goal_plan_steps"
            " WHERE plan_id = ? AND status != 'pending'",
            (plan_id,),
        ).fetchone()
        if int(started["n"]) > 0:
            conn.rollback()
            return None, "计划已有步骤开始执行，不可再编辑"
        conn.execute("DELETE FROM goal_plan_steps WHERE plan_id = ?", (plan_id,))
        for ordinal, item in enumerate(normalized, start=1):
            _insert_step(conn, plan_id, ordinal, item, now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_steps(plan_id), ""


def approve_plan(plan_id: str, steps: list[dict[str, Any]] | None = None
                 ) -> dict[str, Any] | None:
    """用户显式批准：awaiting_approval → active，approved_by 恒 'user'，可原子落步骤。"""
    normalized: list[dict[str, str]] | None = None
    if steps is not None:
        normalized, reason = _clean_items(steps, strict=True)
        if reason:
            return None
    ensure_tables()
    now = _now()
    conn = _get_conn()
    try:
        cur = conn.execute(
            "UPDATE goal_plan_plans SET status = 'active',"
            " approved_by = 'user', approved_at = ?, version = version + 1, updated_at = ?"
            " WHERE plan_id = ? AND status = 'awaiting_approval'",
            (now, now, plan_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            return None
        if normalized is not None:
            conn.execute("DELETE FROM goal_plan_steps WHERE plan_id = ?", (plan_id,))
            for ordinal, item in enumerate(normalized, start=1):
                _insert_step(conn, plan_id, ordinal, item, now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_plan(plan_id)


def supersede_plan(plan_id: str) -> bool:
    """旧「重置」语义兼容入口：归档为 abandoned（不再产生新 superseded 状态）。"""
    return _transition_plan(plan_id, "abandoned")


def abandon_plan(plan_id: str) -> bool:
    """用户放弃：活动 plan → abandoned。"""
    return _transition_plan(plan_id, "abandoned")


def _transition_plan(plan_id: str, to_status: str) -> bool:
    ensure_tables()
    conn = _get_conn()
    try:
        cur = conn.execute(
            "UPDATE goal_plan_plans SET status = ?, updated_at = ?"
            " WHERE plan_id = ? AND status IN"
            " ('awaiting_approval','approved','active')",
            (to_status, _now(), plan_id),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def compute_merged_steps(old_steps: list[dict[str, Any]],
                         items: list[dict[str, str]]) -> list[dict[str, Any]]:
    """滚动合并纯函数：completed/skipped 原位锁定；items 只传未完成步骤。

    非锁定槽位按顺序填入 items：先按标题匹配未消费的旧未完成步以保留 step_id
    与状态/证据，再按序号位置对齐；多余新项追加末尾，未填的旧非锁定槽位移除。
    返回按 ordinal 1..M 重排后的完整步骤 dict 列表（含保留的 activity）。
    """
    locked_idx = [
        i for i, s in enumerate(old_steps)
        if s.get("status") in TERMINAL_STEP_STATUSES
    ]
    locked_map = {i: dict(old_steps[i]) for i in locked_idx}
    slots: list[dict[str, Any] | None] = [locked_map.get(i) for i in range(len(old_steps))]
    remaining_open = [
        s for s in old_steps if s.get("status") not in TERMINAL_STEP_STATUSES
    ]
    item_iter = iter(items)
    for i in range(len(slots)):
        if slots[i] is not None:
            continue
        item = next(item_iter, None)
        if item is None:
            break
        matched = next(
            (s for s in remaining_open if s["title"] == item["title"]), None,
        )
        if matched is None and remaining_open:
            matched = remaining_open[0]
        if matched is not None:
            remaining_open.remove(matched)
            merged = dict(matched)
            title_changed = matched["title"] != item["title"]
            merged["title"] = item["title"]
            merged["detail"] = item.get("detail", "")
            if title_changed and merged["status"] != "in_progress":
                merged["status"] = "pending"
            slots[i] = merged
        else:
            slots[i] = {
                "step_id": _new_id(), "title": item["title"], "detail": item.get("detail", ""),
                "status": "pending", "blocked_reason": "", "evidence": "",
                "run_id": "", "iteration": 0, "started_at": "", "finished_at": "",
                "activity": [],
            }
    for item in item_iter:
        slots.append({
            "step_id": _new_id(), "title": item["title"], "detail": item.get("detail", ""),
            "status": "pending", "blocked_reason": "", "evidence": "",
            "run_id": "", "iteration": 0, "started_at": "", "finished_at": "",
            "activity": [],
        })
    merged_list = [s for s in slots if s is not None]
    for ordinal, step in enumerate(merged_list, start=1):
        step["ordinal"] = ordinal
    return merged_list


def apply_plan_write(conversation_id: str, goal_id: str, items: list[dict[str, Any]],
                     to_status: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str]:
    """plan_write 落库入口：无活动计划则新建，有则滚动合并；返回 (plan, steps, action)。"""
    if to_status not in ("active", "awaiting_approval"):
        return None, [], "非法的计划目标状态"
    clean, reason = _clean_items(items, strict=False)
    if reason:
        return None, [], reason
    ensure_tables()
    now = _now()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_plans WHERE conversation_id = ?"
            " AND status IN ('awaiting_approval','approved','active')"
            " ORDER BY version DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
        if row is None:
            plan_id = _new_id()
            vrow = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM goal_plan_plans"
                " WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            version = int(vrow["v"]) + 1
            conn.execute(
                "INSERT INTO goal_plan_plans"
                " (plan_id, goal_id, conversation_id, version, status,"
                "  approved_by, approved_at, supersedes_plan_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, '', '', '', ?, ?)",
                (plan_id, goal_id or "", conversation_id, version, to_status, now, now),
            )
            for ordinal, item in enumerate(clean, start=1):
                _insert_step(conn, plan_id, ordinal, item, now)
            action = "created"
        else:
            plan_id = row["plan_id"]
            old_rows = conn.execute(
                "SELECT * FROM goal_plan_steps WHERE plan_id = ? ORDER BY ordinal",
                (plan_id,),
            ).fetchall()
            old_steps = [_row_to_step(r) for r in old_rows]
            merged = compute_merged_steps(old_steps, clean)
            status_to_set = (
                "awaiting_approval"
                if row["status"] == "awaiting_approval" and to_status == "awaiting_approval"
                else to_status
            )
            conn.execute(
                "UPDATE goal_plan_plans SET status = ?, version = version + 1, updated_at = ?"
                " WHERE plan_id = ?",
                (status_to_set, now, plan_id),
            )
            conn.execute("DELETE FROM goal_plan_steps WHERE plan_id = ?", (plan_id,))
            for ordinal, step in enumerate(merged, start=1):
                _insert_step(conn, plan_id, ordinal, step, now)
            action = "updated"
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_plan(plan_id), get_steps(plan_id), action


def update_step_status(step_id: str, to_status: str, evidence: str = "",
                       blocked_reason: str = "", run_id: str = "",
                       iteration: int = 0) -> tuple[dict[str, Any] | None, str]:
    """单步跃迁（FSM 校验后落库）。"""
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_steps WHERE step_id = ?", (step_id,)
        ).fetchone()
        if row is None:
            conn.rollback()
            return None, f"step 不存在: {step_id}"
        updated, err = _apply_step_row(conn, row, to_status, evidence, blocked_reason,
                                      run_id, iteration)
        if err:
            conn.rollback()
            return None, err
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    steps = get_steps(updated["plan_id"])
    return next((s for s in steps if s["step_id"] == step_id), None), ""


def _apply_step_row(conn: sqlite3.Connection, row: Any, to_status: str,
                    evidence: str, blocked_reason: str, run_id: str,
                    iteration: int) -> tuple[dict[str, Any], str]:
    from agent.harness.goal_plan_fsm import can_transition  # 局部导入防环

    current = _row_to_step(row)
    ok, reason = can_transition(
        current["status"], to_status,
        evidence=evidence or current["evidence"] or "已执行",
        blocked_reason=(blocked_reason or evidence) if to_status == "blocked" else "",
    )
    if not ok:
        return {}, reason
    now = _now()
    started = current["started_at"] or (now if to_status == "in_progress" else "")
    finished = now if to_status in TERMINAL_STEP_STATUSES else ""
    new_evidence = evidence or current["evidence"]
    new_blocked = (blocked_reason or evidence) if to_status == "blocked" else ""
    conn.execute(
        "UPDATE goal_plan_steps SET status = ?, evidence = ?,"
        " blocked_reason = ?, run_id = COALESCE(NULLIF(?, ''), run_id), iteration = ?,"
        " started_at = ?, finished_at = ?, updated_at = ?"
        " WHERE step_id = ?",
        (to_status, new_evidence, new_blocked, run_id or "", int(iteration or 0),
         started, finished, now, current["step_id"]),
    )
    return {**current, "status": to_status, "evidence": new_evidence,
            "blocked_reason": new_blocked}, ""


def advance_step(plan_id: str, step_no: int, to_status: str, evidence: str = "",
                 note: str = "", run_id: str = "", iteration: int = 0
                 ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool, str]:
    """plan_step 落库：按 1 起始序号跃迁 + 自动衔接下一 pending 步 + 全终结自动 completed。

    返回 (当前步, 下一自动推进步或 None, 计划是否整体完成, 拒绝原因)。
    """
    ensure_tables()
    conn = _get_conn()
    try:
        prow = conn.execute(
            "SELECT * FROM goal_plan_plans WHERE plan_id = ?", (plan_id,)
        ).fetchone()
        if prow is None:
            conn.rollback()
            return None, None, False, "计划不存在"
        if prow["status"] not in ("active", "approved"):
            conn.rollback()
            return None, None, False, "计划不在执行中（待批准计划需先由用户确认）"
        rows = conn.execute(
            "SELECT * FROM goal_plan_steps WHERE plan_id = ? ORDER BY ordinal", (plan_id,)
        ).fetchall()
        target_row = next((r for r in rows if int(r["ordinal"]) == int(step_no)), None)
        if target_row is None:
            conn.rollback()
            return None, None, False, f"没有第 {step_no} 步（当前共 {len(rows)} 步）"
        reason_arg = note or evidence
        step_info, err = _apply_step_row(
            conn, target_row, to_status, evidence, reason_arg, run_id, iteration,
        )
        if err:
            conn.rollback()
            return None, None, False, err
        now = _now()
        next_step: dict[str, Any] | None = None
        plan_completed = False
        if to_status in TERMINAL_STEP_STATUSES:
            remaining = conn.execute(
                "SELECT * FROM goal_plan_steps WHERE plan_id = ? AND status != ?"
                " ORDER BY ordinal",
                (plan_id, "completed"),
            ).fetchall()
            non_skipped = [r for r in remaining if r["status"] != "skipped"]
            if not non_skipped:
                conn.execute(
                    "UPDATE goal_plan_plans SET status = 'completed', updated_at = ?"
                    " WHERE plan_id = ?",
                    (now, plan_id),
                )
                plan_completed = True
            else:
                next_row = next((r for r in non_skipped if r["status"] == "pending"), None)
                if next_row is not None:
                    conn.execute(
                        "UPDATE goal_plan_steps SET status = 'in_progress',"
                        " started_at = COALESCE(NULLIF(started_at, ''), ?), updated_at = ?"
                        " WHERE step_id = ?",
                        (now, now, next_row["step_id"]),
                    )
                    next_step = {
                        **_row_to_step(next_row), "status": "in_progress",
                        "started_at": next_row["started_at"] or now, "updated_at": now,
                    }
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    all_steps = get_steps(plan_id)
    current_step = next((s for s in all_steps if s["step_id"] == step_info["step_id"]), step_info)
    if next_step is not None:
        next_step = next((s for s in all_steps if s["step_id"] == next_step["step_id"]), next_step)
    return current_step, next_step, plan_completed, ""


def append_step_activity(activity_by_step: dict[str, list[dict[str, Any]]]) -> None:
    """批量追加各步骤的工具活动记录到 activity_json（单事务，截断保留最近 N 条）。"""
    if not activity_by_step:
        return
    ensure_tables()
    now = _now()
    conn = _get_conn()
    try:
        for step_id, items in activity_by_step.items():
            if not items:
                continue
            row = conn.execute(
                "SELECT activity_json FROM goal_plan_steps WHERE step_id = ?", (step_id,)
            ).fetchone()
            if row is None:
                continue
            merged = (_load_json_list(row["activity_json"]) + list(items))[-MAX_STEP_ACTIVITY:]
            conn.execute(
                "UPDATE goal_plan_steps SET activity_json = ?, updated_at = ? WHERE step_id = ?",
                (json.dumps(merged, ensure_ascii=False), now, step_id),
            )
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.debug("[plan] activity_json 批量落库失败（忽略本次）: %s", e)
    finally:
        conn.close()


def get_snapshot(conversation_id: str) -> dict[str, Any]:
    if not conversation_id:
        return empty_snapshot()
    try:
        from db.goal_plan_store import get_goal_by_conversation  # 局部导入防环
        goal = get_goal_by_conversation(conversation_id)
        plan = get_latest_plan(conversation_id)
        steps = get_steps(plan["plan_id"]) if plan else []
    except Exception as e:
        logger.warning("[plan] 快照读取失败（降级为空）cid=%s: %s", conversation_id, e)
        return empty_snapshot()
    from agent.harness.goal_plan_fsm import compute_progress  # 局部导入防环
    return {
        "goal": goal, "plan": plan, "steps": steps,
        "progress": compute_progress(steps),
    }


def get_last_superseded_steps(conversation_id: str) -> list[dict[str, Any]]:
    """最近一份被放弃计划里已完成/已跳过的步骤（供上下文参考）。"""
    if not conversation_id:
        return []
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT plan_id FROM goal_plan_plans WHERE conversation_id = ?"
            " AND status IN ('abandoned','superseded') ORDER BY version DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
        if row is None:
            return []
        rows = conn.execute(
            "SELECT * FROM goal_plan_steps WHERE plan_id = ? AND status IN"
            " ('completed','skipped') ORDER BY ordinal",
            (row["plan_id"],),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_step(r) for r in rows]
