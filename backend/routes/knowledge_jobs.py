"""知识库队列路由 —— 任务列表 / 手动重试 / SSE 进度 / 手动触发一次消费。

重试口径与 routes/agent_memory.py 一致：只有 failed 的 job 可重试，其它状态一律 404
（对 pending 重试等于把正在排队的任务重置一遍，纯属误操作）。

SSE 只用在「导入 / 抽取进度」这一个场景：前端需要看到 job 从 pending 走到 done，
轮询会把这个短窗口的请求打成一片。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

import database as db
from knowledge import store
from knowledge.worker import get_global_kb_worker
from sse_utils import sse_event

logger = logging.getLogger(__name__)

router = APIRouter()

_JOB_COLS = (
    "id, kind, doc_id, status, attempts, max_attempts, last_error, "
    "next_run_at, created_at"
)


def _list_jobs(status: "Optional[str]", limit: int) -> "tuple[list[dict], int]":
    conn = db._get_conn()
    try:
        if status:
            total = conn.execute(
                "SELECT COUNT(*) FROM kb_jobs WHERE status = ?", (status,)
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT {_JOB_COLS} FROM kb_jobs WHERE status = ? "
                "ORDER BY created_at DESC, id LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            total = conn.execute("SELECT COUNT(*) FROM kb_jobs").fetchone()[0]
            rows = conn.execute(
                f"SELECT {_JOB_COLS} FROM kb_jobs ORDER BY created_at DESC, id LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows], int(total)
    finally:
        conn.close()


def _snapshot(doc_id: "Optional[str]") -> dict:
    conn = db._get_conn()
    try:
        if doc_id:
            rows = conn.execute(
                f"SELECT {_JOB_COLS} FROM kb_jobs WHERE doc_id = ? "
                "ORDER BY created_at DESC, id LIMIT 50",
                (doc_id,),
            ).fetchall()
            doc = conn.execute(
                "SELECT id, title, status, error, chunk_count FROM kb_documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
        else:
            rows = conn.execute(
                f"SELECT {_JOB_COLS} FROM kb_jobs ORDER BY created_at DESC, id LIMIT 50"
            ).fetchall()
            doc = None
    finally:
        conn.close()
    jobs = [dict(r) for r in rows]
    return {
        "jobs": jobs,
        "doc": dict(doc) if doc else None,
        # 还有 pending（含退避中的重试）就继续推；队列排空即收流。
        "active": any(j.get("status") == "pending" for j in jobs),
    }


@router.get("/knowledge/jobs")
async def list_knowledge_jobs(
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
):
    items, total = await asyncio.to_thread(_list_jobs, status, limit)
    return {"items": items, "total": total}


@router.post("/knowledge/jobs/{job_id}/retry")
async def retry_knowledge_job(job_id: str):
    if not await asyncio.to_thread(store.retry_job, job_id):
        raise HTTPException(status_code=404, detail="job 不存在或非 failed 状态")
    return {"retried": True, "id": job_id}


@router.get("/knowledge/jobs/stream")
async def stream_knowledge_jobs(
    doc_id: Optional[str] = None,
    interval: float = Query(1.0, ge=0.2, le=10.0),
    max_seconds: float = Query(120.0, ge=1.0, le=900.0),
):
    """SSE 进度流：队列有 pending 就继续推，排空或超时收流。

    max_seconds 是硬上限：退避中的重试 job 最长要等 4 分钟，靠它兜住连接，
    不让一个永远 pending 的队列把流挂成常驻。
    """
    async def _gen():
        deadline = time.monotonic() + max_seconds
        last = None
        while time.monotonic() < deadline:
            snap = await asyncio.to_thread(_snapshot, doc_id)
            if snap != last:
                yield sse_event(snap)
                last = snap
            if not snap["active"]:
                break
            await asyncio.sleep(interval)
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/knowledge/worker/run")
async def run_knowledge_worker():
    return await get_global_kb_worker().run_once()
