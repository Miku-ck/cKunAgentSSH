"""goal 结构化存储 + Plan 存储原子 re-export。

- Goal 表 ``goal_plan_goals`` 的 CRUD / 裁决与旧 markdown 工件迁移保留在本模块；
- Plan / step 两表与全部 Plan 存储函数已拆到 ``db/plan_store.py``（统一动态计划，
  兼作工作记忆），此处按仓库约定 re-export 保持 ``goal_plan_store.<fn>`` 可用；
- 建表幂等、按库路径记忆 memo，不进 database.py 迁移链；不建外键；同步函数。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

import db._conn as _conn_mod
from db._conn import _assert_sql_ident, _get_conn
from db._util import _new_id, _now
from db.plan_store import (  # noqa: F401 — 原子模块 re-export，保持原模块属性可用
    MAX_PLAN_STEPS,
    MAX_STEP_DETAIL_LEN,
    MAX_STEP_TITLE_LEN,
    abandon_plan,
    advance_step,
    append_step_activity,
    apply_plan_write,
    approve_plan,
    compute_merged_steps,
    create_plan_with_steps,
    empty_snapshot,
    get_active_plan,
    get_latest_plan,
    get_last_superseded_steps,
    get_plan,
    get_steps,
    get_snapshot,
    replace_plan_steps,
    supersede_plan,
    update_step_status,
)
from db import plan_store as _plan_store

logger = logging.getLogger(__name__)

__all__ = [
    "ensure_tables", "get_goal_by_conversation", "create_goal", "revise_goal",
    "adjudicate_goal", "create_plan_with_steps", "get_active_plan", "get_plan",
    "get_latest_plan", "get_steps", "replace_plan_steps", "approve_plan", "supersede_plan", "abandon_plan",
    "update_step_status", "advance_step", "apply_plan_write", "compute_merged_steps",
    "append_step_activity", "get_snapshot", "get_last_superseded_steps",
    "migrate_legacy_artifacts", "empty_snapshot", "_reset_memo_for_tests",
]

_GOAL_DDL = """
CREATE TABLE IF NOT EXISTS goal_plan_goals (
    goal_id         TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    statement       TEXT NOT NULL DEFAULT '',
    context         TEXT NOT NULL DEFAULT '',
    criteria_json   TEXT NOT NULL DEFAULT '[]',
    status          TEXT NOT NULL DEFAULT 'draft',
    version         INTEGER NOT NULL DEFAULT 1,
    adjudication    TEXT NOT NULL DEFAULT 'pending',
    adjudicated_by  TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_goal_plan_goals_conv
    ON goal_plan_goals(conversation_id);
"""

_ensured_paths: set[str] = set()
_ensure_lock = threading.Lock()


def ensure_tables() -> None:
    """幂等建齐三表（Plan 两表委托 plan_store）。"""
    _plan_store.ensure_tables()
    key = str(getattr(_conn_mod, "_db_path", ""))
    if key in _ensured_paths:
        return
    with _ensure_lock:
        if key in _ensured_paths:
            return
        conn = _get_conn()
        try:
            conn.executescript(_GOAL_DDL)
            conn.commit()
        finally:
            conn.close()
        _ensured_paths.add(key)


def _reset_memo_for_tests() -> None:
    """测试切库后强制下一条语句重新建表（同时清 Plan 域 memo）。"""
    with _ensure_lock:
        _ensured_paths.clear()
    _plan_store._reset_memo_for_tests()


def _load_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw if isinstance(raw, str) else (raw or "[]"))
    except Exception as e:  # 一条坏行不该炸整个快照；记 debug 留痕
        logger.debug("[goal_plan] criteria_json 解析失败，按空列表处理: %s", e)
        return []
    return value if isinstance(value, list) else []


def _row_to_goal(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "goal_id": row["goal_id"],
        "conversation_id": row["conversation_id"],
        "title": row["title"],
        "statement": row["statement"],
        "context": row["context"],
        "criteria": _load_list(row["criteria_json"]),
        "status": row["status"],
        "version": row["version"],
        "adjudication": row["adjudication"],
        "adjudicated_by": row["adjudicated_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_goal_by_conversation(conversation_id: str) -> dict[str, Any] | None:
    """按会话取 goal；无则 None（唯一索引保证至多一条）。"""
    if not conversation_id:
        return None
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_goals WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_goal(row)


def create_goal(conversation_id: str, title: str, statement: str,
                context: str = "", criteria: list | None = None,
                source: str = "user") -> dict[str, Any] | None:
    """新建 goal（status=draft, adjudication=pending, version=1）；已存在返回 None。"""
    if not conversation_id:
        return None
    ensure_tables()
    now = _now()
    goal_id = _new_id()
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT INTO goal_plan_goals"
            " (goal_id, conversation_id, title, statement, context,"
            "  criteria_json, status, version, adjudication, adjudicated_by,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'draft', 1, 'pending', '', ?, ?)",
            (goal_id, conversation_id, title or "", statement or "",
             context or "", json.dumps(criteria or [], ensure_ascii=False),
             now, now),
        )
        conn.commit()
    except sqlite3.IntegrityError as e:
        logger.warning("[goal_plan] 会话 %s 已存在 goal，拒绝重复创建: %s",
                       conversation_id, e)
        return None
    finally:
        conn.close()
    logger.info("[goal_plan] goal 已创建 cid=%s goal_id=%s source=%s",
                conversation_id, goal_id, source)
    return get_goal_by_conversation(conversation_id)


def revise_goal(goal_id: str, expected_version: int,
                patch: dict[str, Any]) -> dict[str, Any] | None:
    """乐观锁修订 goal：WHERE version=expected_version，成功则 version+1。"""
    ensure_tables()
    allowed = ("title", "statement", "context", "criteria", "status")
    sets: list[str] = []
    params: list[Any] = []
    for field in allowed:
        if field not in patch:
            continue
        if field == "status" and patch["status"] not in ("active", "revised", "abandoned"):
            return None
        column = "criteria_json" if field == "criteria" else field
        _assert_sql_ident(column)
        value = json.dumps(patch[field], ensure_ascii=False) if field == "criteria" else patch[field]
        sets.append(f"{column} = ?")
        params.append(value)
    if not sets:
        return None
    sets.append("version = version + 1")
    sets.append("updated_at = ?")
    params.extend([_now(), goal_id, expected_version])
    conn = _get_conn()
    try:
        cur = conn.execute(
            f"UPDATE goal_plan_goals SET {', '.join(sets)}"
            " WHERE goal_id = ? AND version = ?",
            params,
        )
        conn.commit()
        if cur.rowcount != 1:
            return None
    finally:
        conn.close()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_goals WHERE goal_id = ?", (goal_id,)
        ).fetchone()
    finally:
        conn.close()
    return _row_to_goal(row)


def adjudicate_goal(goal_id: str, adjudication: str, achieved: bool,
                    adjudicated_by: str) -> dict[str, Any] | None:
    """用户对 goal 裁决。achieved 仅在 adjudication=user_confirmed 下可达。"""
    if adjudication not in ("pending", "user_confirmed", "auto_suggested"):
        return None
    new_status = "achieved" if (achieved and adjudication == "user_confirmed") else None
    ensure_tables()
    now = _now()
    conn = _get_conn()
    try:
        if new_status:
            cur = conn.execute(
                "UPDATE goal_plan_goals SET status = ?, adjudication = ?,"
                " adjudicated_by = ?, version = version + 1, updated_at = ?"
                " WHERE goal_id = ?",
                (new_status, adjudication, adjudicated_by or "", now, goal_id),
            )
        else:
            cur = conn.execute(
                "UPDATE goal_plan_goals SET adjudication = ?,"
                " adjudicated_by = ?, version = version + 1, updated_at = ?"
                " WHERE goal_id = ?",
                (adjudication, adjudicated_by or "", now, goal_id),
            )
        conn.commit()
        if cur.rowcount != 1:
            return None
    finally:
        conn.close()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM goal_plan_goals WHERE goal_id = ?", (goal_id,)
        ).fetchone()
    finally:
        conn.close()
    return _row_to_goal(row)


# 旧 markdown 工件的编号行拆分：1. / 1、 / 1) / - / * 开头的行视为一步
_STEP_LINE_RE = re.compile(r"^\s*(?:\d+[.、)]|[-*])\s+")
_LEGACY_BASE_DIR = Path.home() / ".ckunagentic" / "workflow"
_LEGACY_FILES = {"spec": "spec.md", "plan": "plan.md", "goal": "goal.md"}


def _legacy_checked_path(base_dir: Path, conversation_id: str, name: str) -> Path | None:
    """旧工件路径的 containment 判据（resolve 后必须仍在 base 内）。"""
    if not conversation_id:
        return None
    try:
        base_root = Path(base_dir).resolve()
        path = (base_root / conversation_id / name).resolve()
    except (OSError, ValueError):
        return None
    if not path.is_relative_to(base_root):
        return None
    return path


def _read_legacy_artifacts(conversation_id: str, base_dir: str | None) -> dict[str, str]:
    base = Path(base_dir) if base_dir else _LEGACY_BASE_DIR

    def _one(name: str) -> str:
        path = _legacy_checked_path(base, conversation_id, name)
        if path is None:
            return ""
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    return {"spec": _one(_LEGACY_FILES["spec"]),
            "plan": _one(_LEGACY_FILES["plan"]),
            "goal": _one(_LEGACY_FILES["goal"])}


def migrate_legacy_artifacts(conversation_id: str,
                             base_dir: str | None = None) -> dict[str, Any] | None:
    """旧 ~/.ckunagentic/workflow/{cid}/{spec,plan,goal}.md 一次性幂等迁移（只读不删原件）。"""
    if not conversation_id:
        return None
    if get_goal_by_conversation(conversation_id) is not None:
        return None
    arts = _read_legacy_artifacts(conversation_id, base_dir)
    goal_text = (arts.get("goal") or "").strip()
    plan_text = (arts.get("plan") or "").strip()
    spec_text = (arts.get("spec") or "").strip()
    if not (goal_text or plan_text or spec_text):
        return None
    criteria: list[dict[str, Any]] = []
    if goal_text:
        criteria = [{"id": "c1", "text": goal_text, "met": False, "evidence": ""}]
    goal = create_goal(conversation_id, title="", statement=goal_text,
                       context=spec_text, criteria=criteria, source="migration")
    if goal is None:
        return None
    steps: list[dict[str, Any]] = []
    if plan_text:
        for line in plan_text.splitlines():
            if _STEP_LINE_RE.match(line):
                steps.append({"title": _STEP_LINE_RE.sub("", line).strip()[:120],
                              "detail": ""})
    if not steps:
        return None
    plan = create_plan_with_steps(conversation_id, goal["goal_id"], steps,
                                  status="awaiting_approval")
    logger.info("[goal_plan] 旧工件迁移完成 cid=%s goal=%s plan=%s steps=%d",
                conversation_id, bool(goal), bool(plan), len(steps))
    return plan
