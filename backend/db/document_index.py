"""文档产物索引 — documents 表（独立存储域，不进 database.py 迁移链）。

与 ``db/goal_plan_store.py`` / ``db/run_checkpoints.py`` 同范式：
- ``CREATE TABLE IF NOT EXISTS`` 幂等、首用即建；memo 按库路径记忆；
- SQL 全部静态字面量，外部输入一律参数绑定；
- 连接复用 ``db._conn._get_conn()``（同一 SQLite 库 / WAL / PRAGMA）；
- 全部同步函数（调用方自行 ``asyncio.to_thread``）。

文件系统仍是内容事实源（受控目录），本表只做产物索引：
- 多轮文档操作按 ``conversation_id`` 查最近产物（document_update / document_read）；
- 后续产物列表 / 删除 / 保留策略的数据底座（``deleted_at`` 软删除）。
存储边界：绝不在本表存磁盘绝对路径（``path``），对外只暴露公开契约字段。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

import db._conn as _conn_mod
from db._conn import _get_conn

logger = logging.getLogger(__name__)

__all__ = [
    "ensure_tables",
    "record_document",
    "get_document",
    "get_latest_for_conversation",
    "list_documents",
    "mark_deleted",
    "_reset_memo_for_tests",
]

_DDL = """
CREATE TABLE IF NOT EXISTS documents (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL DEFAULT '',
    run_id          TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    format          TEXT NOT NULL DEFAULT '',
    filename        TEXT NOT NULL DEFAULT '',
    size_bytes      INTEGER NOT NULL DEFAULT 0,
    sha256          TEXT NOT NULL DEFAULT '',
    version         INTEGER NOT NULL DEFAULT 1,
    parent_id       TEXT NOT NULL DEFAULT '',
    created_at      INTEGER NOT NULL DEFAULT 0,
    deleted_at      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_documents_conversation
    ON documents(conversation_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_documents_parent
    ON documents(parent_id);
"""

_ensured_paths: set[str] = set()
_ensure_lock = threading.Lock()

_COLUMNS = (
    "id", "conversation_id", "run_id", "title", "format", "filename",
    "size_bytes", "sha256", "version", "parent_id", "created_at", "deleted_at",
)


def ensure_tables() -> None:
    """幂等建表（同一路径只执行一次 DDL）。"""
    key = str(getattr(_conn_mod, "_db_path", ""))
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
    """测试切库后强制下一条语句重新建表（生产路径不用）。"""
    with _ensure_lock:
        _ensured_paths.clear()


def _row_to_doc(row: Any) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    return {col: row[col] for col in _COLUMNS}


def record_document(
    artifact: dict[str, Any],
    *,
    conversation_id: str = "",
    run_id: str = "",
) -> Optional[dict[str, Any]]:
    """写入/更新产物索引行（以 artifact 为唯一字段来源，幂等 upsert）。"""
    doc_id = str(artifact.get("id") or "").strip()
    if not doc_id:
        return None
    ensure_tables()
    created_at = int(artifact.get("created_at") or time.time())
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT INTO documents"
            " (id, conversation_id, run_id, title, format, filename,"
            "  size_bytes, sha256, version, parent_id, created_at, deleted_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)"
            " ON CONFLICT(id) DO UPDATE SET"
            "  conversation_id = excluded.conversation_id,"
            "  run_id = excluded.run_id,"
            "  title = excluded.title,"
            "  format = excluded.format,"
            "  filename = excluded.filename,"
            "  size_bytes = excluded.size_bytes,"
            "  sha256 = excluded.sha256,"
            "  version = excluded.version,"
            "  parent_id = excluded.parent_id",
            (
                doc_id,
                str(conversation_id or ""),
                str(run_id or ""),
                str(artifact.get("title") or ""),
                str(artifact.get("format") or ""),
                str(artifact.get("filename") or ""),
                int(artifact.get("size_bytes") or 0),
                str(artifact.get("sha256") or ""),
                max(1, int(artifact.get("version") or 1)),
                str(artifact.get("parent_id") or ""),
                created_at,
            ),
        )
        conn.commit()
    except Exception as e:
        logger.warning("[document_index] 记录产物失败 id=%s: %s", doc_id, e)
        return None
    finally:
        conn.close()
    return get_document(doc_id)


def get_document(doc_id: str) -> Optional[dict[str, Any]]:
    """按 doc id 查询产物索引行（含已软删除行，调用方按 deleted_at 判断）。"""
    if not doc_id:
        return None
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM documents WHERE id = ?", (doc_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_doc(row)


def get_latest_for_conversation(conversation_id: str) -> Optional[dict[str, Any]]:
    """会话最近一份未删除产物（多轮修改/读取的默认指向）。"""
    if not conversation_id:
        return None
    ensure_tables()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM documents WHERE conversation_id = ? AND deleted_at = 0"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_doc(row)


def list_documents(
    conversation_id: str = "", limit: int = 50, offset: int = 0,
) -> list[dict[str, Any]]:
    """列出未删除产物（最近在前）；conversation_id 为空时跨会话列出。"""
    ensure_tables()
    limit = max(1, min(200, int(limit or 50)))
    offset = max(0, int(offset or 0))
    conn = _get_conn()
    try:
        if conversation_id:
            rows = conn.execute(
                "SELECT * FROM documents WHERE conversation_id = ? AND deleted_at = 0"
                " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (conversation_id, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM documents WHERE deleted_at = 0"
                " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
    finally:
        conn.close()
    return [_row_to_doc(r) for r in rows if r is not None]


def mark_deleted(doc_id: str) -> bool:
    """软删除产物索引行；返回是否命中。"""
    if not doc_id:
        return False
    ensure_tables()
    conn = _get_conn()
    try:
        cur = conn.execute(
            "UPDATE documents SET deleted_at = ? WHERE id = ? AND deleted_at = 0",
            (int(time.time()), doc_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
