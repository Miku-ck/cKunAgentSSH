"""进程内 WorkerPool：并发限流 + 主机写锁 + 共享 token 预算池 + 异常隔离。

调度纪律：
- recon / verify（只读类）：Semaphore 限并发（默认 3）；
- write：先按 target_host 抢主机互斥锁，再抢并发槽 —— 同机写严格串行，
  且排队中的写任务不占并发槽（避免同机写排队把其他主机的只读任务饿死）；
- 单 Worker 异常/取消一律收敛为 Artifact（status=failed/canceled），绝不炸整批 gather；
- 共享预算池超限时停止后续新任务并取消仍在运行的任务，已完成 Artifact 照常回收。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent.workers.contracts import WorkerArtifact, WorkerTask
from agent.workers.governed_loop import run_governed_loop

logger = logging.getLogger(__name__)


class BudgetLedger:
    """共享 token 账本：记录每次 LLM 调用的增量，超 cap 返回 False 通知收尾/停止。"""

    def __init__(self, token_cap: int = 0) -> None:
        self.token_cap = max(0, int(token_cap))
        self.used_tokens = 0

    def add(self, prompt: int, completion: int) -> bool:
        self.used_tokens += max(0, int(prompt)) + max(0, int(completion))
        return not (self.token_cap > 0 and self.used_tokens > self.token_cap)

    @property
    def exhausted(self) -> bool:
        return self.token_cap > 0 and self.used_tokens >= self.token_cap


class WorkerPool:
    def __init__(self, max_concurrency: int = 3, token_cap: int = 0) -> None:
        self.max_concurrency = max(1, int(max_concurrency))
        self.token_cap = max(0, int(token_cap))
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sem: asyncio.Semaphore | None = None
        self._host_locks: dict[str, asyncio.Lock] = {}

    def _bind_loop(self) -> None:
        """锁原语跟随事件循环惰性绑定（避免跨 asyncio.run 复用实例时报跨循环错误）。"""
        loop = asyncio.get_running_loop()
        if self._loop is not loop or self._sem is None:
            self._loop = loop
            self._sem = asyncio.Semaphore(self.max_concurrency)
            self._host_locks = {}

    async def run_batch(
        self,
        tasks: list[WorkerTask],
        *,
        tool_ctx: Any,
        reins: Any,
        saddle: Any,
        model_cfg: dict[str, Any] | None = None,
        llm_factory: Any = None,
    ) -> list[WorkerArtifact]:
        """并发执行一批 WorkerTask，返回与输入顺序严格一致的 Artifact 列表。"""
        self._bind_loop()
        assert self._sem is not None
        sem = self._sem
        ledger = BudgetLedger(self.token_cap)
        results: dict[int, WorkerArtifact] = {}

        async def _invoke(idx: int, task: WorkerTask) -> None:
            art: WorkerArtifact
            if ledger.exhausted:
                results[idx] = WorkerArtifact(
                    task_id=task.task_id, goal=task.goal, target_host=task.target_host,
                    status="canceled", error="共享 token 预算在任务启动前已耗尽，未执行",
                )
                return
            try:
                llm = llm_factory() if callable(llm_factory) else llm_factory
                art = await run_governed_loop(
                    goal=task.goal, system_prompt=task.system_prompt,
                    extra_context=task.extra_context, allowed_tools=task.allowed_tools,
                    tool_ctx=tool_ctx, reins=reins, saddle=saddle,
                    model_cfg=model_cfg, llm=llm,
                    max_iterations=task.max_iterations, timeout_s=task.timeout_s,
                    task_id=task.task_id, kind=task.kind, target_host=task.target_host,
                    ssh_session_id=task.ssh_session_id,
                    budget_tokens=task.budget_tokens, budget_guard=ledger.add,
                )
            except asyncio.CancelledError:
                art = WorkerArtifact(
                    task_id=task.task_id, goal=task.goal, target_host=task.target_host,
                    status="canceled", error="任务被取消",
                )
            except Exception as e:  # 单 Worker 异常隔离：不影响兄弟任务
                logger.warning("WorkerPool 子任务异常 task=%s: %s", task.task_id, e)
                art = WorkerArtifact(
                    task_id=task.task_id, goal=task.goal, target_host=task.target_host,
                    status="failed", error=str(e),
                )
            results[idx] = art

        async def _gated(idx: int, task: WorkerTask) -> None:
            # write 先拿主机锁（排队不占 sem 槽），再拿并发槽；非写任务直接抢并发槽
            if task.kind == "write" and task.target_host:
                lock = self._host_locks.setdefault(task.target_host, asyncio.Lock())
                async with lock:
                    async with sem:
                        await _invoke(idx, task)
            else:
                async with sem:
                    await _invoke(idx, task)

        runner_tasks = [asyncio.create_task(_gated(i, t)) for i, t in enumerate(tasks)]
        try:
            await asyncio.gather(*runner_tasks)
        except asyncio.CancelledError:
            for rt in runner_tasks:
                rt.cancel()
            await asyncio.gather(*runner_tasks, return_exceptions=True)
            raise

        ordered: list[WorkerArtifact] = []
        for i, t in enumerate(tasks):
            art = results.get(i) or WorkerArtifact(
                task_id=t.task_id, goal=t.goal, status="failed", error="未产出结果")
            ordered.append(art)
        return ordered
