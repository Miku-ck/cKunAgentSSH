"""知识库后台 worker —— kb_jobs 队列的单并发消费者（形态照 agent/consciousness_tick.py）。

为什么不共用 memory_jobs：memory_jobs 是 Reconciler 的唯一消费端且 kind 值域固定，
混入 kb_* kind 会让记忆对账吃到不认识的 payload。

重试与退避全在 store.fail_job 里（attempts+1、指数退避 next_run_at、到上限转 failed），
本模块只做「取 job → 执行 → finish/fail」；任何 job 异常都只 logger.warning + fail_job，
主循环不陪葬。
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime
from typing import Awaitable, Callable

from db._util import _now

from . import embed as _embed
from . import ingest as _ingest
from . import store
from . import style_learner as _style

logger = logging.getLogger(__name__)

MAX_JOBS_PER_TICK = 5

# 取队列时多拿一些：本模块只消费自己认识的 kind，不认识的（extract / normalize /
# parse，留给后续阶段）必须原样留在队列里，不能把取数窗口占满。
_QUEUE_SCAN = 50

# 用户画像学习：自调度 job。没有它 `kb_user_profile` 永远是空表 —— ingest/decay
# 在生产里零调用，路由只暴露读与人工改，学习通路等于不存在。
# 走 job 而非独立后台循环：worker 已经是 kb_jobs 的单并发消费者，画像学习与
# 切片 / 抽取共用同一条消费通道与同一套失败退避，不多起一个常驻循环。
JOB_PROFILE = "profile"
PROFILE_INTERVAL_S = 300
_PROFILE_LAST_KEY = "knowledge.profile.last_run"

JobHandler = Callable[[dict], Awaitable[None]]
_handlers: "dict[str, JobHandler]" = {}


def register_job_handler(kind: str, fn: JobHandler) -> None:
    """注册某种 kind 的处理器（图谱抽取等后续阶段接进来，不必改本文件）。"""
    _handlers[kind] = fn


async def _handle_chunk(job: dict) -> None:
    await asyncio.to_thread(_ingest.rechunk_document, job.get("doc_id") or "")


async def _handle_embed(job: dict) -> None:
    ids = await asyncio.to_thread(_embed.pending_embed_chunk_ids, job.get("doc_id") or "")
    if ids:
        await _embed.embed_chunks(ids)


async def _handle_reindex(job: dict) -> None:
    doc_id = job.get("doc_id") or ""
    await asyncio.to_thread(_ingest.rechunk_document, doc_id)
    ids = await asyncio.to_thread(_embed.pending_embed_chunk_ids, doc_id)
    if ids:
        await _embed.embed_chunks(ids)


def _profile_last_run() -> str:
    conn = store._conn()
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (_PROFILE_LAST_KEY,)
        ).fetchone()
        return str(row[0] or "") if row else ""
    except sqlite3.Error as e:
        # 表还没建（知识库未启用）：按「从未跑过」处理，由下游决定是否入队
        logger.debug("读画像调度水位失败: %s", e)
        return ""
    finally:
        conn.close()


def _mark_profile_ran() -> None:
    conn = store._conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES (?,?,?)",
            (_PROFILE_LAST_KEY, _now(), _now()),
        )
        conn.commit()
    except sqlite3.Error as e:
        # 水位写不回去只影响「下次是否重复跑」，本轮学习结果已落库，不整体回滚
        logger.warning("写画像调度水位失败，下一轮可能提前重跑: %s", e)
    finally:
        conn.close()


async def _handle_profile(job: dict) -> None:
    """按游标学新用户消息 + 衰减长期无证据的项。两者都是纯 SQL，不调模型。"""
    summary = await asyncio.to_thread(_style.ingest)
    decayed = await asyncio.to_thread(_style.decay)
    await asyncio.to_thread(_mark_profile_ran)
    logger.info(
        "用户画像学习：收集 %d 条消息，应用 %d 项，跳过 %d 项，衰减 %d 项",
        summary.get("collected", 0), summary.get("applied", 0),
        summary.get("skipped", 0), decayed,
    )


def _maybe_enqueue_profile() -> bool:
    """距上次学习超过间隔就投一条 profile job。已有一条 pending 时不重复投。"""
    last = _profile_last_run()
    if last:
        try:
            elapsed = (
                datetime.strptime(_now(), "%Y-%m-%d %H:%M:%S")
                - datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
            ).total_seconds()
        except ValueError as e:
            # 脏水位（手改库 / 迁移残留）不该让调度永久卡住：按「该跑了」处理
            logger.debug("画像调度水位 %r 无法解析，本轮直接入队: %s", last, e)
            elapsed = PROFILE_INTERVAL_S
        if elapsed < PROFILE_INTERVAL_S:
            return False
    # 判重不能用 next_jobs：它滤掉退避未到期的 pending job，失败退避中的画像
    # 会被当成「没有 pending」而重复入队。list_jobs(status='pending') 覆盖退避态。
    if any(j.get("kind") == JOB_PROFILE for j in store.list_jobs(status="pending", limit=100)):
        return False
    store.enqueue_job(JOB_PROFILE, None, {}, priority=9)
    return True


_handlers.update({
    "chunk": _handle_chunk,
    "embed": _handle_embed,
    "reindex": _handle_reindex,
    JOB_PROFILE: _handle_profile,
})


class KBWorker:
    """kb_jobs 的后台消费者：单并发、每 tick 至多 MAX_JOBS_PER_TICK 个 job。"""

    def __init__(self, interval_seconds: int = 30):
        self.interval_seconds = interval_seconds
        self._task: "asyncio.Task | None" = None
        self._stop_event = asyncio.Event()
        # 互斥锁：手动触发（POST /knowledge/worker/run）与后台循环共用同一条消费通道
        self._lock = asyncio.Lock()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            logger.warning("KBWorker 已在运行")
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("KBWorker 已启动 (interval=%ds)", self.interval_seconds)

    def ensure_started(self) -> None:
        """懒启动：没有任何知识文档时不该为它付后台查询开销。幂等。"""
        if self._task is None or self._task.done():
            self.start()

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop_event.set()
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass  # 取消是 stop() 的预期终态，不是故障
        self._task = None
        logger.info("KBWorker 已停止")

    async def _run_loop(self) -> None:
        try:
            # 启动后先等一个间隔，避免与启动初始化抢资源
            await asyncio.sleep(self.interval_seconds)
            while not self._stop_event.is_set():
                try:
                    await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("KBWorker 单轮消费失败，进入下一轮")
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=self.interval_seconds
                    )
                except asyncio.TimeoutError:
                    pass  # 正常超时，进入下一轮
        except asyncio.CancelledError:
            logger.info("KBWorker 主循环被取消")
            raise

    async def run_once(self) -> dict:
        """消费一轮，返回 {done, failed, skipped}。"""
        async with self._lock:
            jobs = await asyncio.to_thread(store.next_jobs, _QUEUE_SCAN)
            done = failed = skipped = 0
            for job in jobs:
                if done + failed >= MAX_JOBS_PER_TICK:
                    break
                kind = job.get("kind") or ""
                handler = _handlers.get(kind)
                if handler is None:
                    skipped += 1
                    continue
                try:
                    await handler(job)
                    await asyncio.to_thread(store.finish_job, job["id"])
                    done += 1
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.warning(
                        "知识库 job %s(kind=%s) 失败: %s", job.get("id"), kind, e)
                    await asyncio.to_thread(store.fail_job, job["id"], str(e))
                    failed += 1
            # 自调度放在消费之后：本轮入队的 profile job 留给下一 tick 消费 ——
            # 若放在取队列之前，画像会挤占本 tick 的 MAX_JOBS_PER_TICK 名额，
            # 并让「一次 run_once 恰好消费一个 chunk job」的既有语义多出一个 done。
            try:
                await asyncio.to_thread(_maybe_enqueue_profile)
            except Exception:
                # 调度自身失败不该拖垮消费循环（画像是增强信息，不是主链路）
                logger.warning("用户画像自调度失败，本轮跳过", exc_info=True)
            return {"done": done, "failed": failed, "skipped": skipped}


# ── 全局单例（供 main.py 启动 / 路由手动触发）──

_global_worker: "KBWorker | None" = None


def get_global_kb_worker() -> KBWorker:
    global _global_worker
    if _global_worker is None:
        _global_worker = KBWorker()
    return _global_worker
