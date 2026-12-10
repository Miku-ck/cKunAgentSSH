"""知识库后台任务队列（kb_jobs）的存取。

从 `store.py` 拆出的域：队列的六个动作（投递 / 取任务 / 结单 / 失败退避 / 重试 / 列表）
只碰 `kb_jobs` 一张表，与文档 / 切片 / 检索三块没有共享状态，留在 store.py 里只会把
那个文件顶过 800 行门禁。`store.py` 原样 re-export，调用方仍写 `store.enqueue_job(...)`。

连接口径与 store.py 完全一致（`db/_conn.py` 的线程本地连接池：取连接、写操作显式
commit、finally 里 close —— 池的 close 是 rollback-and-keep-alive）。这里直接用
`db._conn._get_conn()`，不经 store 转发：store 的 `_conn()` 本来就是这一行，转发只会
引入 `store ↔ jobs_store` 的循环导入。
"""
import json
from typing import Any

from db import _conn as _conn_mod
from db._util import _new_id, _now


def _conn():
    return _conn_mod._get_conn()


def enqueue_job(
    kind: str,
    doc_id: "str | None" = None,
    payload: "dict[str, Any] | None" = None,
    priority: int = 5,
) -> str:
    """投递知识库后台任务（嵌入 / 抽取 / 重建索引…），返回 job id。"""
    jid = f"kj-{_new_id()}"
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO kb_jobs (id, kind, doc_id, payload, priority, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                jid, kind, doc_id,
                json.dumps(payload or {}, ensure_ascii=False),
                priority, _now(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return jid


def next_jobs(limit: int = 20) -> "list[dict[str, Any]]":
    """取可执行任务：pending、未超重试上限、且已过退避时间（next_run_at 空或已到期）。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM kb_jobs WHERE status = 'pending' "
            "AND attempts < max_attempts "
            "AND (next_run_at IS NULL OR next_run_at <= datetime('now')) "
            "ORDER BY priority, created_at, id LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def finish_job(job_id: str) -> bool:
    conn = _conn()
    try:
        cur = conn.execute(
            "UPDATE kb_jobs SET status = 'done', finished_at = ?, next_run_at = NULL "
            "WHERE id = ?",
            (_now(), job_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def fail_job(job_id: str, error: str) -> None:
    """失败一次：attempts+1，指数退避 next_run_at = now + 30s * 2**attempts；
    attempts 达到 max_attempts 时转 failed（不再被 next_jobs 取到）。

    退避基数取**自增后**的 attempts：第一次失败等 60s、第二次 120s、第三次 240s。
    """
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT attempts, max_attempts FROM kb_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return
        attempts = int(row["attempts"]) + 1
        if attempts >= int(row["max_attempts"]):
            conn.execute(
                "UPDATE kb_jobs SET attempts = ?, status = 'failed', last_error = ?, "
                "next_run_at = NULL, finished_at = ? WHERE id = ?",
                (attempts, error[:500], _now(), job_id),
            )
        else:
            delay = 30 * (2 ** attempts)
            conn.execute(
                "UPDATE kb_jobs SET attempts = ?, status = 'pending', last_error = ?, "
                "next_run_at = datetime('now', ?) WHERE id = ?",
                (attempts, error[:500], f"+{delay} seconds", job_id),
            )
        conn.commit()
    finally:
        conn.close()


def retry_job(job_id: str) -> bool:
    """仅 failed 可重试（重置 attempts / 退避时间）；其他状态返回 False。"""
    conn = _conn()
    try:
        cur = conn.execute(
            "UPDATE kb_jobs SET status = 'pending', attempts = 0, next_run_at = NULL, "
            "finished_at = NULL WHERE id = ? AND status = 'failed'",
            (job_id,),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_jobs(status: "str | None" = None, limit: int = 50) -> "list[dict[str, Any]]":
    conn = _conn()
    try:
        if status:
            rows = conn.execute(
                "SELECT * FROM kb_jobs WHERE status = ? ORDER BY created_at DESC, id LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM kb_jobs ORDER BY created_at DESC, id LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
