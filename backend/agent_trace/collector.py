"""非阻塞批量采集管线 — 有界内存队列 + 单后台写线程 + fail-open。

原则：
- 业务侧 submit_* 一律 ``put_nowait``，永不阻塞等待；队列满时优先丢低优先级
  event（计数并累计到 trace.dropped_events），绝不拖慢 Agent 主循环。
- 批量合并：span / trace upsert 在同一批内按主键取最新状态（幂等 upsert，合并无损），
  单事务一次提交；人工标注列由 store 层保护不被覆盖。
- 实时读取：活动中的 trace 与最新 span 状态同时保存在有界内存镜像中，REST 读取
  合并 DB + 内存镜像，运行中零刷盘延迟即可看到最新步骤。
- 旧 tool_calls 兼容表写入也由本队列顺序执行（按 span_id 精确配对，不再用 FIFO
  猜测并行工具结果归属），且独立 try/except 不影响新表批次。
"""
from __future__ import annotations

import asyncio
import copy
import logging
import queue
import threading
import time
from typing import Any

from . import store

logger = logging.getLogger(__name__)

_LOW = "low"
_NORM = "normal"


class TraceCollector:
    """进程内单例采集器（测试可自建实例并手动 flush_sync）。"""

    def __init__(self, max_queue: int = 4000, flush_interval_s: float = 0.35,
                 batch_size: int = 200, auto_start: bool = True,
                 write_compat_tool_calls: bool = True) -> None:
        self._q: queue.Queue = queue.Queue(maxsize=max_queue)
        self._flush_interval = max(0.05, flush_interval_s)
        self._batch_size = max(10, batch_size)
        self._auto_start = auto_start
        self._write_compat = write_compat_tool_calls
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pop_lock = threading.Lock()
        self._apply_lock = threading.Lock()
        self._mirror_lock = threading.Lock()
        self._subs_lock = threading.Lock()

        self._live_traces: dict[str, dict] = {}
        self._live_spans: dict[str, dict] = {}
        self._subs: dict[str, list[tuple[Any, asyncio.Queue]]] = {}
        self._legacy_tool_rows: dict[str, str] = {}
        # 已删除会话轨迹的墓碑集合（dict 保插入序、有界 5000）：防止删除瞬间仍在队列里
        # 或在途 run 后续提交的 span/trace 把已删轨迹重新 upsert 回 trace_runs（复活）。
        self._deleted_traces: dict[str, None] = {}

        self.enqueued = 0
        self.flushed = 0
        self.dropped_low = 0
        self.dropped_high = 0
        self.write_errors = 0
        self._dropped_by_trace: dict[str, int] = {}
        self._last_full_warn = 0.0

    # ── 生命周期 ──────────────────────────────────────────────────────────

    def ensure_started(self) -> None:
        if not self._auto_start:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        with self._apply_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="agent-trace-writer", daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout)
        try:
            self.flush_sync()
        except Exception as e:
            logger.warning("轨迹采集器停止时刷盘失败: %s", e)

    # ── 业务侧非阻塞提交 ──────────────────────────────────────────────────

    def _put(self, kind: str, key: str, payload: Any, prio: str,
             trace_id: str = "") -> bool:
        try:
            self._q.put_nowait((kind, key, payload, prio))
            self.enqueued += 1
            self.ensure_started()
            return True
        except queue.Full:
            if prio == _LOW:
                self.dropped_low += 1
                if trace_id:
                    self._dropped_by_trace[trace_id] = (
                        self._dropped_by_trace.get(trace_id, 0) + 1
                    )
                    if len(self._dropped_by_trace) > 2000:
                        for stale_tid in list(self._dropped_by_trace.keys())[:100]:
                            if stale_tid not in self._live_traces:
                                self._dropped_by_trace.pop(stale_tid, None)
            else:
                self.dropped_high += 1
            now = time.monotonic()
            if now - self._last_full_warn > 10.0:
                self._last_full_warn = now
                logger.warning(
                    "轨迹采集队列已满，丢弃非关键观测数据（累计丢低优=%d 高优=%d）",
                    self.dropped_low, self.dropped_high,
                )
            return False

    def submit_trace(self, row: dict) -> None:
        tid = row["trace_id"]
        if tid in self._deleted_traces:
            return
        # 深拷贝隔离：调用方后续原地改 trace 字段绝不污染已提交的镜像与队列快照
        snap = copy.deepcopy(row)
        with self._mirror_lock:
            if tid in self._deleted_traces:
                return
            self._live_traces[tid] = snap
        self._put("trace", tid, snap, _NORM, tid)

    def submit_span(self, row: dict, notify: str = "") -> None:
        tid = row["trace_id"]
        if tid in self._deleted_traces:
            return
        # 深拷贝隔离：Span 的 input.messages / meta 在会话内会被原地追加或更新，
        # 浅拷贝会让历史快照被事后改写（例如下一轮 extend 进同一个 messages 列表）。
        snap = copy.deepcopy(row)
        with self._mirror_lock:
            if tid in self._deleted_traces:
                return
            self._live_spans[row["span_id"]] = snap
        ok = self._put("span", row["span_id"], snap, _NORM, tid)
        if notify and ok:
            self.publish(tid, {
                "type": notify,
                "trace_id": tid,
                "span": self.public_span_dict(snap),
            })

    def submit_event(self, ev: dict) -> None:
        if ev.get("trace_id", "") in self._deleted_traces:
            return
        # 队列满时优先丢 span_event（低优先级）
        self._put("event", "", ev, _LOW, ev.get("trace_id", ""))

    def submit_compat(self, job: dict) -> None:
        if job.get("run_id", "") in self._deleted_traces:
            return
        self._put("compat", job.get("span_id", ""), job, _NORM, job.get("run_id", ""))

    def submit_dropped_count(self, trace_id: str, count: int) -> None:
        if trace_id in self._deleted_traces:
            return
        self._put("dropcount", trace_id, count, _NORM, trace_id)

    def purge_conversation(self, conversation_id: str,
                           trace_ids: list[str] | None = None) -> list[str]:
        """标记某会话轨迹已删除：清内存镜像并立墓碑，阻止在途批次/运行中 run 写回复活。

        锁顺序与 ``_apply`` 一致（先 ``_apply_lock`` 后 ``_mirror_lock``），保证与
        正在落盘的批次互斥：已开始的批次先写完再由调用方删 DB；后续批次被墓碑过滤。
        """
        tid_set = set(trace_ids or [])
        with self._apply_lock:
            with self._mirror_lock:
                for tid, t in self._live_traces.items():
                    if t.get("conversation_id") == conversation_id:
                        tid_set.add(tid)
                for tid in tid_set:
                    self._deleted_traces[tid] = None
                while len(self._deleted_traces) > 5000:
                    self._deleted_traces.pop(next(iter(self._deleted_traces)), None)
                for tid in tid_set:
                    self._live_traces.pop(tid, None)
                    self._dropped_by_trace.pop(tid, None)
                stale_sids = [
                    sid for sid, s in self._live_spans.items()
                    if s.get("trace_id") in tid_set
                ]
                for sid in stale_sids:
                    self._live_spans.pop(sid, None)
                    self._legacy_tool_rows.pop(sid, None)
        for tid in tid_set:
            with self._subs_lock:
                self._subs.pop(tid, None)
        return sorted(tid_set)

    # ── 读取（DB + 内存镜像合并）────────────────────────────────────────

    def overlay_spans(self, trace_id: str, db_spans: list[dict]) -> list[dict]:
        with self._mirror_lock:
            live = {
                sid: dict(s) for sid, s in self._live_spans.items()
                if s.get("trace_id") == trace_id
            }
        if not live:
            return db_spans
        by_id = {s["span_id"]: s for s in db_spans}
        for sid, row in live.items():
            # 内存里的状态比 DB 新（未刷盘或刷盘在途）：若 DB 已是终态而内存为 running，
            # 只有内存也更新时才覆盖 —— seq 不变，比较 end_ms / 是否 running。
            prev = by_id.get(sid)
            if prev is not None and prev.get("status") in ("success", "failed", "interrupted") and row.get("status") == "running":
                continue
            merged_row = store.hydrate_local_span(row)
            if prev is not None:
                # 人工标注以 DB 为准（live 内存行可能是标注前生成的）
                merged_row["thumb"] = prev.get("thumb")
                merged_row["annotation"] = prev.get("annotation") or ""
            by_id[sid] = merged_row
        return sorted(by_id.values(), key=lambda s: (s.get("seq", 0), s.get("start_ms", 0)))

    def get_live_trace(self, trace_id: str) -> dict | None:
        with self._mirror_lock:
            t = self._live_traces.get(trace_id)
            return copy.deepcopy(t) if t is not None else None

    def stats(self) -> dict:
        return {
            "queue_size": self._q.qsize(),
            "queue_max": self._q.maxsize,
            "enqueued": self.enqueued,
            "flushed": self.flushed,
            "dropped_low": self.dropped_low,
            "dropped_high": self.dropped_high,
            "write_errors": self.write_errors,
            "open_traces": len(self._live_traces),
        }

    # ── SSE 订阅（collector 线程经 call_soon_threadsafe 投递）──────────────

    def subscribe(self, trace_id: str, loop: asyncio.AbstractEventLoop,
                  maxsize: int = 500) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        with self._subs_lock:
            self._subs.setdefault(trace_id, []).append((loop, q))
        return q

    def unsubscribe(self, trace_id: str, q: asyncio.Queue) -> None:
        with self._subs_lock:
            lst = self._subs.get(trace_id, [])
            self._subs[trace_id] = [(lp, item) for lp, item in lst if item is not q]
            if not self._subs[trace_id]:
                self._subs.pop(trace_id, None)

    @staticmethod
    def _safe_q_put(q: asyncio.Queue, item: Any) -> None:
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            # 消费端太慢时丢实时通知帧，REST 仍可全量对齐 —— 不阻塞写线程
            logger.debug("轨迹 SSE 订阅队列已满，丢弃一帧实时通知")

    def publish(self, trace_id: str, frame: dict) -> None:
        with self._subs_lock:
            targets = list(self._subs.get(trace_id, []))
        for loop, q in targets:
            try:
                if loop.is_closed():
                    continue
                loop.call_soon_threadsafe(self._safe_q_put, q, frame)
            except Exception as e:
                logger.debug("轨迹 SSE 帧投递失败（订阅者可能已关闭）: %s", e)

    # ── 后台批量写入 ──────────────────────────────────────────────────────

    @staticmethod
    def _public_span(row: dict) -> dict:
        return {
            "span_id": row["span_id"],
            "trace_id": row["trace_id"],
            "parent_id": row.get("parent_id"),
            "seq": row.get("seq", 0),
            "span_type": row.get("span_type", "tool"),
            "name": row.get("name", ""),
            "status": row.get("status", "running"),
            "start_ms": row.get("start_ms", 0),
            "end_ms": row.get("end_ms"),
            "duration_ms": row.get("duration_ms", 0),
            "input_preview": row.get("input_preview", ""),
            "output_preview": row.get("output_preview", ""),
            "meta": row.get("meta") or {},
        }

    def public_span_dict(self, canonical: dict) -> dict:
        from .redact import prepare_payload

        ip = canonical.get("_input_prep")
        inp_prev = ip["preview"] if ip else prepare_payload(canonical.get("input"))["preview"]
        op = canonical.get("_output_prep")
        out_prev = op["preview"] if op else prepare_payload(canonical.get("output"))["preview"]
        row = {
            **canonical,
            "input_preview": canonical.get("input_preview") or inp_prev,
            "output_preview": canonical.get("output_preview") or out_prev,
        }
        return self._public_span(row)

    def _loop(self) -> None:
        while not self._stop.is_set():
            # _pop_lock 保证后台线程与 flush_sync 不会并发取批后乱序 _apply
            with self._pop_lock:
                if self._stop.is_set():
                    break
                try:
                    first = self._q.get(timeout=min(0.1, self._flush_interval))
                except queue.Empty:
                    continue
                batch = [first]
                deadline = time.monotonic() + 0.05
                while len(batch) < self._batch_size and time.monotonic() < deadline:
                    try:
                        batch.append(self._q.get_nowait())
                    except queue.Empty:
                        break
                try:
                    self._apply(batch)
                except Exception as e:
                    logger.warning("轨迹后台批次落盘异常（fail-open，继续运行）: %s", e, exc_info=True)
                finally:
                    for _ in batch:
                        self._q.task_done()

    def flush_sync(self) -> int:
        """同步排空当前队列并落盘（run 结束 / 测试 / 关停调用）。"""
        total = 0
        with self._pop_lock:
            while True:
                batch = []
                while len(batch) < self._batch_size * 4:
                    try:
                        batch.append(self._q.get_nowait())
                    except queue.Empty:
                        break
                if not batch:
                    break
                try:
                    self._apply(batch)
                except Exception as e:
                    logger.warning("轨迹同步刷盘批次异常（fail-open）: %s", e, exc_info=True)
                finally:
                    for _ in batch:
                        self._q.task_done()
                total += len(batch)
                if total >= 50000:
                    logger.warning("轨迹同步刷盘达到单次上限，剩余队列交由后台线程处理")
                    break
        return total

    def _apply(self, items: list[tuple]) -> None:
        with self._apply_lock:
            traces: dict[str, dict] = {}
            spans: dict[str, dict] = {}
            events: list[dict] = []
            compat_jobs: list[dict] = []
            dropcounts: dict[str, int] = {}
            blobs: dict[str, tuple[str, int]] = {}

            for kind, _key, payload, _prio in items:
                if kind == "trace":
                    if payload["trace_id"] not in self._deleted_traces:
                        traces[payload["trace_id"]] = dict(payload)
                elif kind == "span":
                    if payload.get("trace_id") in self._deleted_traces:
                        continue
                    # 浅拷贝顶层避免写入 _input_prep 缓存时污染 live 镜像顶层 dict；
                    # 嵌套 input/output 全程只读（span_to_storage 内部经 redact_value 生成新对象）
                    spans[payload["span_id"]] = dict(payload)
                elif kind == "event":
                    if payload.get("trace_id") not in self._deleted_traces:
                        events.append(payload)
                elif kind == "compat":
                    if payload.get("run_id") not in self._deleted_traces:
                        compat_jobs.append(payload)
                elif kind == "dropcount":
                    if payload not in self._deleted_traces:
                        dropcounts[payload] = dropcounts.get(payload, 0) + 1

            # 合并队列满丢弃的低优先级事件累计计数（单调累加器，写绝对值避免跨批累加丢失）
            with self._mirror_lock:
                for tid, total_n in self._dropped_by_trace.items():
                    if tid in self._deleted_traces:
                        continue
                    if tid in traces:
                        traces[tid]["dropped_events"] = max(
                            int(traces[tid].get("dropped_events", 0)), total_n)
                    elif tid in self._live_traces:
                        trow = dict(self._live_traces[tid])
                        trow["dropped_events"] = max(int(trow.get("dropped_events", 0)), total_n)
                        traces[tid] = trow
                        self._live_traces[tid] = dict(trow)

            try:
                storage_spans = []
                for srow in spans.values():
                    db_row, extra_blobs = store.span_to_storage(srow)
                    storage_spans.append(db_row)
                    blobs.update(extra_blobs)
                store.apply_batch(list(traces.values()), storage_spans, events, blobs)
                self.flushed += 1
            except Exception as e:
                self.write_errors += 1
                logger.warning("轨迹批次写入失败（本批 %d span / %d trace 丢弃，不影响业务）: %s",
                               len(spans), len(traces), e)
                # 写失败时不清理 live 镜像，下一次读取仍能拿到最新状态
                self._run_compat_jobs(compat_jobs)
                return

            # 刷盘成功后清理镜像：终态 trace 与已闭合 span 不再需要内存驻留
            with self._mirror_lock:
                for tid, t in traces.items():
                    cur = self._live_traces.get(tid)
                    if cur is not None and cur.get("status") != "running" and t.get("status") != "running":
                        self._live_traces.pop(tid, None)
                for sid, s in spans.items():
                    cur = self._live_spans.get(sid)
                    if cur is not None and cur.get("status") != "running" and s.get("status") != "running":
                        self._live_spans.pop(sid, None)

            self._run_compat_jobs(compat_jobs)

            # trace 终态时推送 trace.finished 帧并清理订阅
            for tid, t in traces.items():
                if t.get("status") not in ("running", "waiting_confirmation"):
                    self.publish(tid, {
                        "type": "trace.finished", "trace_id": tid,
                        "status": t.get("status", ""),
                    })
                    # 已终结轨迹的内存镜像若还有 running span（兜底未闭合项），清掉
                    with self._mirror_lock:
                        for sid in [k for k, v in self._live_spans.items()
                                    if v.get("trace_id") == tid]:
                            self._live_spans.pop(sid, None)

    def _run_compat_jobs(self, jobs: list[dict]) -> None:
        if not jobs or not self._write_compat:
            return
        try:
            from db import agent_runs as ar_db
        except Exception as e:
            logger.debug("tool_calls 兼容层不可用（跳过兼容行写入）: %s", e)
            return

        for job in jobs:
            sid = job.get("span_id", "")
            try:
                if job["op"] == "add":
                    if sid in self._legacy_tool_rows:
                        continue
                    row_id = ar_db.add_tool_call(
                        agent_run_id=job["run_id"],
                        iteration=int(job.get("iteration") or 0),
                        tool_name=str(job.get("tool_name", "")),
                        arguments=str(job.get("arguments", "{}")),
                    )
                    self._legacy_tool_rows[sid] = row_id
                    while len(self._legacy_tool_rows) > 10000:
                        self._legacy_tool_rows.pop(next(iter(self._legacy_tool_rows)))
                elif job["op"] == "update":
                    row_id = self._legacy_tool_rows.get(sid)
                    if row_id:
                        ar_db.update_tool_call(
                            tool_call_id=row_id,
                            result=str(job.get("result", "")),
                            success=bool(job.get("success", True)),
                            duration_ms=int(job.get("duration_ms") or 0),
                        )
                        self._legacy_tool_rows.pop(sid, None)
                elif job["op"] == "forget":
                    for k in job.get("span_ids", []):
                        self._legacy_tool_rows.pop(k, None)
            except Exception as e:
                # 旧 tool_calls 兼容写失败只告警（测试精简库可能无该表），不影响新轨迹
                logger.debug("tool_calls 兼容行写入跳过（%s）: %s", job.get("op"), e)


# 进程级单例（惰性启动后台线程；import main 不会拉线程也不会拉 harness）
_DEFAULT: TraceCollector | None = None
_DEFAULT_LOCK = threading.Lock()


def get_collector() -> TraceCollector:
    global _DEFAULT
    if _DEFAULT is None:
        with _DEFAULT_LOCK:
            if _DEFAULT is None:
                _DEFAULT = TraceCollector()
    return _DEFAULT
