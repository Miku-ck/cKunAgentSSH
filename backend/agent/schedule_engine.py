"""
定时任务调度引擎 — 负责按「分钟间隔 / 每天 / 每周 / 每月」周期触发一次 Agent 运行。

设计：
- 全局单例 ScheduleEngine（由 main.py lifespan 启停）。
- 后台循环每 30s 扫描一次启用的任务，用 next_run_at 判定是否到期。
- 到期后在后台 asyncio 任务里执行一次「无头」Agent 运行（复用 Harness），
  把最终回答写入 schedule_runs.summary，并刷新 next_run_at 防止重入。
- next_run_at 统一以 UTC naive 字符串存储（与 database._now() 一致）。

时区说明：用户填写的 time_hour/time_minute/weekday/day_of_month 视为本地时间，
计算 next_run 时先转成等价 UTC 瞬时再比较，避免与数据库 UTC 时间戳错位。
"""
import asyncio
import calendar
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import database as db
from prompts import SSH_MODE
from agent.electron_bridge import ElectronBridge
from agent.environment_policy import EnvironmentResolution, resolve_run_environment
from agent.memory import mstore

logger = logging.getLogger(__name__)

_SCHEDULE_POLL_SECONDS = 30
_SCHEDULE_MAX_ITERATIONS = 8
# S7-05：同一时刻最多跑几个定时 Agent run。开机首 tick 会把所有到期任务一次性扇出
# （每个 = 一条 connect_ssh + 一份模型调用 + 一份熔断预算），而 _executing 只做
# per-schedule 去重，原先没有任何全局上限；ssh-manager 的 SESSION_LIMIT=64 会被
# 几十条并发会话顶穿，连用户自己的终端都连不上。
_MAX_CONCURRENT_SCHEDULE_RUNS = 4
_SCHEDULE_CONVERSATION_PREFIX = "sched-"
# schedule_runs 清理节流间隔（秒）
_RUNS_PRUNE_INTERVAL_S = 6 * 3600
# 模型未配置 temperature 时的兜底值（与 models_config 列默认值一致）
_DEFAULT_TEMPERATURE = 0.7
# 与 AgentConfig.top_p 的默认值同口径（contracts.py）
_DEFAULT_TOP_P = 0.9

# ── 巡检判读（方案 Phase 3：感知层推模式闭环）────────────────────────────────
# 巡检类任务要求模型在报告末尾输出固定标记行，run 完成后由后处理正则提取：
#   [巡检结论] 正常           → 零痕迹（不打扰，走既有状态回写路径）
#   [巡检结论] 异常: <摘要>   → 报告写入 memories(kind='inspection_report')，
#                               并置 schedules.last_abnormal_at
# 判读零新增 LLM 调用（复用 run 本身的输出解析）；缺标记按正常处理
# （fail-open）：旧任务格式与未要求标记的任务都不报错。
_INSPECT_VERDICT_RE = re.compile(
    r"^\s*\[巡检结论\]\s*(异常|正常)\s*[:：]?\s*(.*)$", re.MULTILINE
)
# 巡检类任务识别：空 prompt 即默认「例行检查」；否则按关键词启发式
_INSPECT_TASK_KEYWORDS = ("巡检", "检查", "健康", "监控", "体检")
_INSPECT_VERDICT_HINT = (
    "巡检结论标记：请在报告的最末尾单独一行输出固定标记，供系统自动判读：\n"
    "全部正常时输出：[巡检结论] 正常\n"
    "存在异常时输出：[巡检结论] 异常: <一句话摘要，说明最严重的问题>\n"
    "标记行必须严格按上述格式，单独成行，不要加任何前后缀。"
)
# 沉淀进记忆库的报告正文上限（与 runbook 同量级，防超长报告撑爆注入预算）
_INSPECT_REPORT_MAX_CHARS = 4000
# 巡检异常摘要独立截断：标记行冒号后的 (.* ) 可能被模型塞进长文本
_INSPECT_SUMMARY_MAX_CHARS = 200
# webhook 推送超时（方案 Phase 4）
_WEBHOOK_TIMEOUT_S = 10.0


def _is_inspection_task(sched: dict) -> bool:
    """巡检类任务识别：空 prompt 即默认「例行检查」，否则按关键词启发式。"""
    prompt = (sched.get("task_prompt") or "").strip()
    if not prompt:
        return True
    return any(k in prompt for k in _INSPECT_TASK_KEYWORDS)


def _extract_inspect_verdict(report: str):
    """提取最后一个 [巡检结论] 标记行 → (结论, 摘要)；无标记返回 None（fail-open）。"""
    last = None
    for m in _INSPECT_VERDICT_RE.finditer(report or ""):
        last = m
    if not last:
        return None
    return last.group(1), (last.group(2) or "").strip()


def _redact_webhook_err(e: Exception) -> str:
    """webhook 异常消息去密：httpx 的 HTTPStatusError/连接错误会把完整请求 URL
    （企微/钉钉机器人 key 就在 query 串里）塞进消息，直接落日志泄漏群机器人凭证。"""
    msg = f"{type(e).__name__}: {e}"
    return re.sub(r"(?i)(key|token|access_token)=([^&\s]+)", r"\1=***", msg)


async def _notify_webhook(content: str) -> None:
    """巡检异常 webhook 推送（方案 Phase 4）。

    企微/钉钉群机器人兼容格式（msgtype:text）。降级铁律：全程自吞异常，
    失败重试 1 次后放弃，绝不向巡检主流程抛任何东西；未配置（空串）= 关闭。
    """
    # httpx 按需导入：它自身 + rich/pygments 依赖实测 130ms，而本模块在 lifespan
    # 里被 import（见 main.py），放到顶层就等于每次启动都付一遍 —— 实际上只有
    # 配了 webhook 且真的推送失败时才会用到。
    import httpx

    try:
        url = (await asyncio.to_thread(db.get_app_setting, "notify.webhook_url") or "").strip()
        if not url:
            return
        payload = {"msgtype": "text", "text": {"content": content}}
        last_err: Exception | None = None
        for attempt in range(2):  # 首次 + 失败重试 1 次
            try:
                async with httpx.AsyncClient(timeout=_WEBHOOK_TIMEOUT_S) as client:
                    resp = await client.post(url, json=payload)
                    resp.raise_for_status()
                    return
            except Exception as e:
                last_err = e
                logger.warning("巡检 webhook 推送失败（第 %d 次）: %s",
                               attempt + 1, _redact_webhook_err(e))
        logger.warning("巡检 webhook 推送重试后仍失败，已放弃: %s",
                       _redact_webhook_err(last_err) if last_err else "unknown")
    except Exception as e:  # noqa: BLE001 — 降级铁律
        logger.warning("巡检 webhook 推送异常（静默跳过）: %s", e)


def _num_param(value, default: float) -> float:
    """数值型模型参数取值：只有缺失/NULL 才用默认值。

    `model_cfg.get("temperature") or 0.7` 会把 0.0 静默抬成 0.7 —— 设置页允许
    temperature=0（ge=0，确定性输出），交互式运行按 0 走、定时任务按 0.7 走，
    同一模型配置两条通道行为不一致。
    """
    return default if value is None else float(value)


class ScheduleEngine:
    """后台定时任务调度器（单例）。"""

    def __init__(self, poll_seconds: int = _SCHEDULE_POLL_SECONDS):
        self._poll_seconds = poll_seconds
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._executing: set[str] = set()  # 正在执行的 schedule_id，防重入
        # 审查修复（P2）：登记进行中的 _run_task — 原 stop() 只取消轮询循环，
        # 已 create_task 的任务（无引用、detached）会继续跑 SSH 会话，
        # schedule_runs 在进程退出后滞留 'running'
        self._running_tasks: dict[str, asyncio.Task] = {}
        # 后台 best-effort 任务（如 prune）强引用集合：事件循环只持弱引用，
        # 裸 create_task 的结果可能在执行前被 GC 回收（CPython 文档明确警告），
        # 与上方 _running_tasks 同一纪律，靠 done-callback 自动摘除。
        self._bg_tasks: set[asyncio.Task] = set()
        # 未配置默认模型的一次性提醒标志：无头 run 前置拦截后，每进程只 warning 一次
        self._no_model_warned = False
        # 删除任务时被打断的 schedule_id：区分 CancelledError 文案
        # （"任务已删除" vs "服务停止"），避免 cancel 与 finally 的竞态误写
        self._deleted_sids: set[str] = set()
        self._last_prune_at = 0.0  # schedule_runs 清理节流（monotonic）
        # S7-05：全局并发闸门。见 _run_task 处的说明。
        self._run_slots = asyncio.Semaphore(_MAX_CONCURRENT_SCHEDULE_RUNS)

    # ── 生命周期 ──
    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("ScheduleEngine 已启动 (poll=%ds)", self._poll_seconds)

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._stop_event.set()
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        # 审查修复（P2）：取消进行中的定时任务并等待其把 DB 状态落定
        # （_run_task 的 except CancelledError 会标记 run 为 failed/中断）
        if self._running_tasks:
            for t in self._running_tasks.values():
                if not t.done():
                    t.cancel()
            await asyncio.gather(*self._running_tasks.values(), return_exceptions=True)
            self._running_tasks.clear()

    async def _reap_stale_runs(self) -> None:
        """把上一次进程存活期遗留的 running 行收尸为 failed（S7-04）。

        running 的唯一出口是那个已经随进程死掉的 task：后端被杀或崩溃后由
        BackendManager 自动重启（Electron 主进程不受影响），没人回收这些行，
        于是 schedules.last_status 停在 running，前端 isRunning(s) 据此把
        「编辑」「立即执行」置灰，用户只能删了重建；自愈要等到下次到期
        （daily 任务 ≈ 最长 24 小时），interval=1min 的任务则几乎每 60 次重启必中一次。
        """
        try:
            rows = await asyncio.to_thread(db.list_schedules)
            reaped = 0
            for s in rows:
                reaped += await asyncio.to_thread(
                    db.fail_running_schedule_runs,
                    s["id"], "后端重启导致本次执行中断",
                )
                if s.get("last_status") == "running":
                    await asyncio.to_thread(db.mark_schedule_run, s["id"], "failed")
            if reaped:
                logger.warning(
                    "schedule 引擎启动收尸：%d 条滞留 running 的 run 已标 failed", reaped)
        except Exception as e:
            logger.warning("schedule 遗留 running 收尸失败: %s", e)

    def ensure_started(self) -> None:
        self.start()

    # ── 后台循环 ──
    async def _run_loop(self) -> None:
        # 启动后先扫一遍（对遗留/新建任务立即生效），之后按周期轮询。
        # try 必须在 while 之内：原实现整圈包在单个 try 里，一次 _tick_once 抛异常
        # （DB 瞬时 locked、next_run_at 脏值）就让自动调度永久停摆，
        # 而且日志之后毫无征兆 —— 只有下一次 create_schedule/run_now 的
        # ensure_started 才会把它救回来。
        await self._reap_stale_runs()
        while not self._stop_event.is_set():
            try:
                await self._tick_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(
                    "ScheduleEngine tick 失败，%ds 后重试: %s", self._poll_seconds, e
                )
            await asyncio.sleep(self._poll_seconds)

    async def _tick_once(self) -> None:
        schedules = await asyncio.to_thread(db.list_enabled_schedules)
        now = utcnow()
        for s in schedules:
            if s["id"] in self._executing:
                continue
            due = False
            if not s.get("next_run_at"):
                due = True
            else:
                try:
                    due = _parse_ts(s["next_run_at"]) <= now
                except Exception:
                    due = True
            if due:
                # 审查修复：必须 await — trigger 是 async def，原实现未 await
                # 导致协程被静默丢弃，后台轮询从未真正触发任何到期定时任务
                # （next_run_at 也不推进，自动调度整体失效，仅手动"立即执行"可用）
                await self.trigger(s)

    async def trigger(self, sched: dict, *, manual: bool = False) -> bool:
        """触发一次执行：先刷新 next_run_at，再后台跑 Agent。

        返回 False 表示该任务正在执行、本次触发被丢弃（路由据此回 409，
        而不是对着用户谎报「已触发立即执行」）。

        manual=True（用户点"立即执行"）不推进 next_run_at：手动跑不消耗本次
        定时。若手动执行期间恰好到期，tick 被 _executing 防重入跳过，执行完
        后的下一个 tick（≤poll_seconds）发现 next_run_at 已是过去值自动补跑，
        即"延后执行"而非"吞掉"。
        """
        sid = sched["id"]
        if sid in self._executing:
            logger.info("schedule=%s 正在执行，跳过重复触发", sid)
            return False
        # 去重标记必须落在第一个 await 之前：原实现先 await 线程池写 next_run_at
        # 再 add，轮询 tick 与手动「立即执行」同时到达时两边都通过上面的检查，
        # 同一个定时任务并发跑两个 Agent run（双开 SSH、双份模型开销），
        # 且先结束那个的 finally 会把后起任务的标记和 _running_tasks 条目一起清掉。
        self._executing.add(sid)
        try:
            if not manual:
                next_at = compute_next_run(sched)
                await asyncio.to_thread(db.set_schedule_next_run, sid, next_at)
        except Exception as e:
            # S7-03 修复：next_run 没推进成功也照常起跑 ⇒ 这一行仍是到期态，下个
            # tick（≤poll_seconds）依旧判为 due 再触发一次，无上限、无退避、无失败
            # 计数：每轮都是一次无头 Agent run + SSH 会话 + 模型计费，等于无人值守地
            # 反复对目标机执行远程命令。改为 fail-closed —— 本次不起跑，把推进留给
            # 下一轮 tick；日志也如实说「未推进」，原案文「计算 next_run 失败」把
            # 真失败点（DB 写那一跳）说成了计算。
            logger.warning(
                "schedule=%s 未能推进 next_run，本次不起跑（下轮 tick 重试）: %r", sid, e)
            self._executing.discard(sid)
            return False
        # 审查修复：执行标记须保持到任务结束（_run_task 的 finally 中移除）。
        # 原实现在 DB 写入后立即 discard，任务尚未开始就释放了去重锁，
        # 运行时间超过 tick 间隔（30s）的任务会被每次 tick 重复触发，
        # 并发启动多个 Agent 运行。
        try:
            t = asyncio.get_running_loop().create_task(self._run_task(sched.copy()))
            self._running_tasks[sid] = t
        except Exception:
            # 无运行循环或 create_task 失败：回滚标记，避免任务永久卡死
            self._executing.discard(sid)
            raise
        self._maybe_prune_runs()
        return True

    async def remove_schedule(self, sid: str) -> bool:
        """删除定时任务的唯一实现（REST DELETE 与 AI 工具 cancel 共用）。

        先取消在途执行体（无头 Agent 会继续操作 SSH，不能让它跑在已删除的
        任务上），把滞留 running 的 run 行标为终态，再删 schedules 行
        （schedule_runs 由 FK CASCADE 一并删除）。
        不 await 被取消的 task：DELETE 需及时返回，收尾交给 _run_task 自己跑。
        """
        t = self._running_tasks.get(sid)
        if t is not None and not t.done():
            self._deleted_sids.add(sid)
            t.cancel()
            # 未开始执行的 task 被 cancel 时协程体（含 _run_task 的 finally）根本
            # 不会运行，_executing/_running_tasks 条目会永久泄漏 —— done callback
            # 兜底回收；对已跑完 finally 的 task 这些 discard 是幂等空操作
            t.add_done_callback(lambda _t, s=sid: (
                self._executing.discard(s),
                self._running_tasks.pop(s, None),
                self._deleted_sids.discard(s),
            ))
        await asyncio.to_thread(
            db.fail_running_schedule_runs, sid, "任务已删除，执行被取消"
        )
        return await asyncio.to_thread(db.delete_schedule, sid)

    def _maybe_prune_runs(self) -> None:
        """低频清理 schedule_runs（每 6h 最多一次，best-effort）。

        放在 trigger 末尾而非 tick 循环：只在实际有触发活动时顺带清理，
        空转的 tick 不碰 DB；to_thread 避免同步 sqlite 占用事件循环。
        """
        now = time.monotonic()
        if now - self._last_prune_at < _RUNS_PRUNE_INTERVAL_S:
            return
        self._last_prune_at = now
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # 无运行循环（单测直调）— 跳过即可
        # 审查修复：原裸 create_task 不持强引用，loop 只留弱引用 → prune 任务可能在
        # 跑完前被 GC 回收（CPython asyncio 文档明确警告），best-effort 清理会静默不执行；
        # 且其异常"never retrieved"只留噪声。改为登记 _bg_tasks，done 时摘除并回收异常。
        task = loop.create_task(asyncio.to_thread(db.prune_schedule_runs))
        self._bg_tasks.add(task)

        def _on_done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                logger.warning("schedule_runs 清理失败（best-effort）: %s", t.exception())

        task.add_done_callback(_on_done)

    # ── 无头执行 ──
    async def _run_task(self, sched: dict) -> None:
        """带全局闸门的入口：排队而不是丢弃，超出槽位的 run 错峰开跑（S7-05）。

        等待槽位期间还没写 schedule_runs，所以不会留下假的 running 行；但如果在这
        期间被 cancel（删除任务 / 关停），_run_task_inner 的 finally 根本没跑过 ——
        得在这里自己回收 _executing/_running_tasks，否则该 schedule 到进程重启前
        都被当成「执行中」，再也不会触发。inner 的 finally 也做同样的 discard，
        两处都是幂等操作。
        """
        sid = sched["id"]
        try:
            async with self._run_slots:
                await self._run_task_inner(sched)
        except asyncio.CancelledError:
            self._executing.discard(sid)
            self._running_tasks.pop(sid, None)
            self._deleted_sids.discard(sid)
            raise

    async def _run_task_inner(self, sched: dict) -> None:
        sid = sched["id"]
        run_id = uuid.uuid4().hex[:12]
        started = db._now()
        run_in_db = False
        try:
            # 审查修复：DB 初始化移入 try — 原实现在 try 外执行，DB 异常时
            # finally 不执行，_executing 标记永不释放，该任务被永久视为执行中，
            # 后续所有 tick 全部跳过直至进程重启
            await asyncio.to_thread(db.create_schedule_run, sid, run_id)
            await asyncio.to_thread(
                db.mark_schedule_run, sid, "running", last_run_at=started, last_run_id=run_id
            )
            run_in_db = True
            content, err, state, target_host = await self._run_agent_once(sched, run_id)
            snippet = (content or "").strip()
            # S7-01 修复：终态由 done.state 决定，不再「正文非空就算 completed」。
            # driver 的四条终止路径（成本熔断 / MAX_REACHED / 循环检测 force_terminate /
            # human_help_needed）都只发 warning + done、不发 error，而 MAX_REACHED 在
            # 正文为空时还会用工具日志合成一份摘要当 content —— 于是被腰斩的巡检在
            # 执行历史里躺着一份看起来完全正常的 completed 报告。
            if state and state != "completed":
                status = "failed"
                err = err or f"run 未正常收敛（终态 {state}）"
            else:
                status = "failed" if (not snippet and err) else "completed"
            await asyncio.to_thread(
                db.update_schedule_run, run_id,
                status=status, summary=snippet, error=err or "",
            )
            await asyncio.to_thread(db.mark_schedule_run, sid, status)
            logger.info("schedule=%s run=%s %s", sid, run_id, status)
            # 巡检判读后处理（方案 Phase 3）：正常零痕迹；异常沉淀巡检报告。
            # 后处理只增不改，任何失败都不影响已写回的任务状态。
            if status == "completed" and snippet:
                try:
                    await self._handle_inspection_verdict(sched, snippet, target_host)
                except Exception as pe:
                    logger.warning("schedule=%s run=%s 巡检判读后处理失败（不影响任务状态）: %s",
                                   sid, run_id, pe)
        except asyncio.CancelledError:
            # 审查修复（P2）：关停取消 — 把 run 标记为中断后重新抛出，
            # 否则 schedule_runs 永久滞留 'running'
            cancelled_by_delete = sid in self._deleted_sids
            logger.warning(
                "schedule=%s run=%s 被%s取消", sid, run_id, "删除" if cancelled_by_delete else "关停"
            )
            if run_in_db:
                try:
                    await asyncio.to_thread(
                        db.update_schedule_run, run_id,
                        status="failed",
                        error="任务已删除，执行被取消" if cancelled_by_delete else "服务停止，任务被中断",
                    )
                    await asyncio.to_thread(db.mark_schedule_run, sid, "failed")
                except BaseException:
                    pass
            raise
        except Exception as e:
            # 未配置默认模型属纯配置缺失（非代码缺陷）：不打完整异常栈，
            # warning 每进程只提醒一次，run 行仍落带指引的 failed 记录。
            # 设置页补上默认模型后下轮 tick 自然恢复。
            if isinstance(e, RuntimeError) and "未配置默认模型" in str(e):
                if not self._no_model_warned:
                    self._no_model_warned = True
                    logger.warning(
                        "schedule=%s run=%s 未配置默认模型，定时任务暂不执行"
                        "（在设置页将某个模型设为默认后自动恢复；本提醒仅出现一次）",
                        sid, run_id)
            else:
                logger.exception("schedule=%s run=%s 执行失败", sid, run_id)
            await asyncio.to_thread(
                db.update_schedule_run, run_id, status="failed", error=f"{type(e).__name__}: {e}"
            )
            await asyncio.to_thread(db.mark_schedule_run, sid, "failed")
        finally:
            self._executing.discard(sid)
            self._running_tasks.pop(sid, None)
            self._deleted_sids.discard(sid)
            # 审查修复（P2）：清理本 run 的内存 todo 列表 — 定时 run 走独立
            # 路径，不经过交互式 Agent 的清理钩子，模块级 dict 会缓慢泄漏
            try:
                from agent.tools.builtin.todo_write import clear_todos
                clear_todos(run_id)
            except Exception:
                pass

    async def _run_agent_once(self, sched: dict, run_id: str) -> tuple[str, str, str, str]:
        """组装 Harness 无头运行一次，返回 (最终 report 文本, 内部错误信息, 终态, 目标主机名)。

        终态来自 driver 的 done 事件 payload（completed / failed / max_reached /
        human_help…），它是「这次到底收敛了没有」的唯一权威 —— S7-01：定时任务
        的成败判据必须吃它，不能吃正文是否非空。

        目标主机名来自连接配置的反查（不是 sched['target_host']：那一列存的是
        连接 ID，前端下拉选的是连接）—— 巡检报告要写人能认、能检索的主机名。
        """
        # 执行栈按需导入：本模块在 lifespan 里被 import（见 main.py），若把
        # harness → driver → reins 整条链放在模块顶层，就会在启动关键路径上付一次
        # 实测 70ms+ 的导入成本 —— 而定时任务真正跑起来才会用到它。
        from agent.cost_tracker import CostTracker
        from agent.harness import Harness, HarnessConfig
        from agent.harness.contracts import AgentConfig as HarnessAgentConfig
        from agent.harness.llm_client import StreamLLMClient

        model_cfg = await asyncio.to_thread(self._resolve_model)
        if not model_cfg:
            raise RuntimeError("未配置默认模型，无法执行定时任务")

        # 专家接线：存量任务迁移时已绑 general_ops，新建默认 general（spec §6.2）。
        # 解析必须先于 SSH 建连 fail-closed（与 headless_run.run_headless_once 同序）：
        # slug 非法抛 ValueError 若落在 connect_ssh 之后、try/finally 之外，
        # 已建会话无人断开 —— 每个 tick 泄漏一条连接。
        from agent.expert_policy import build_identity_section, resolve_expert
        _expert_slug = (sched.get("expert_slug") or "general").strip() or "general"
        _expert_row = await asyncio.to_thread(db.get_expert_by_slug, _expert_slug)
        if _expert_row is None:
            raise ValueError(f"定时任务绑定的专家不存在: {_expert_slug}")
        _identity_section = build_identity_section(resolve_expert(_expert_row))
        system_prompt = _build_schedule_system_prompt(sched, _identity_section)

        model_name = model_cfg.get("model_id") or model_cfg.get("id") or ""
        ctx_limit = int(model_cfg.get("max_tokens") or 16384)

        harness = Harness(HarnessConfig(
            base_url=model_cfg["base_url"],
            api_key=model_cfg.get("api_key") or "",
            model=model_name,
            max_context_tokens=ctx_limit,
        ))
        llm_client = StreamLLMClient(
            base_url=model_cfg["base_url"],
            api_key=model_cfg.get("api_key") or "",
        )
        from agent.tools import create_registry
        tool_registry = create_registry()
        cost_tracker = CostTracker(model_id=model_name)
        harness.assemble(
            llm_client=llm_client,
            tool_registry=tool_registry,
            cost_tracker=cost_tracker,
        )

        prompt = (sched.get("task_prompt") or "").strip()
        if not prompt:
            prompt = "对当前环境执行一次例行检查，输出结构化报告。"
        host = (sched.get("target_host") or "").strip() or None

        # ── 自动建立 SSH 会话：无头执行无预建会话，按连接 ID 临时建轻量会话 ──
        # 把真实会话 ID 交给 Agent 使用；任务结束后在 finally 中关闭，避免连接泄漏。
        from agent.electron_bridge import BridgeError, BridgeErrorCode, classify_bridge_error
        bridge = ElectronBridge()
        ssh_session_id = ""
        if host:
            # 1. 环境变量检查 — 快速拒绝未配置的场景
            if not bridge.is_available():
                raise BridgeError(
                    BridgeErrorCode.NOT_CONFIGURED,
                    "定时任务需要 Electron bridge，但未注入端口/token",
                )
            # 2. 探活检查 — 组装 Harness/LLM 开销大（数百毫秒），提前确认桥服务
            #    可达可避免资源浪费；失败意味着端口/token 过期（孤儿进程、主进程
            #    未启动等），给出明确操作指引。
            #    用 probe() 而非 ping()：需要具体失败原因码写入 run summary。
            #    原实现把 ping 的所有失败一律报成 PORT_CLOSED，导致"端口在监听但
            #    无响应（假监听/超时）"被错误描述为"端口已关闭"，把排查方向带偏。
            try:
                probe_error = await bridge.probe()
            except Exception as e:
                # probe 内部已全量捕获异常，此处仅为防御未来改动
                probe_error = classify_bridge_error(e)
            if probe_error is not None:
                # ElectronBridge 从不暴露 port（连接端口在 bridge_relay 侧），
                # 曾在此读 bridge.port → AttributeError 顶掉 BridgeError，
                # 把「桥不可达」的诊断信息换成一条属性错误
                logger.warning("schedule=%s 桥接探活失败 [%s]", sched["id"], probe_error.value)
                raise BridgeError(probe_error)
            # 3. 正式建连
            try:
                conn = await bridge.connect_ssh(host)
                ssh_session_id = str(conn.get("sessionId") or "")
                if not ssh_session_id:
                    raise BridgeError(
                        BridgeErrorCode.HTTP_ERROR,
                        "connect_ssh 返回空 sessionId",
                    )
                logger.info("schedule=%s 已为目标主机建立会话 %s", sched["id"], ssh_session_id)
            except BridgeError:
                raise
            except Exception as e:
                # 非结构化异常 — 反向推断桥接错误码
                code = classify_bridge_error(e)
                logger.warning("schedule=%s 为目标主机建会话失败（connection=%s）: [%s] %s",
                               sched["id"], host, code, e)
                raise BridgeError(code, str(e), original=e if isinstance(e, Exception) else None)

        # ── 环境与目标主机：与交互式 /agent/run 同源（服务端按连接配置判定）──
        # 原先两处都缺：environment 硬编码 "prod"（test 主机上的巡检也被当成
        # 生产强化、审计环境列还记成 prod），且没传 target_host —— prod 主机上
        # 预登记的 `@prod-db|...` 条目在定时任务里永远不命中，主机限域授权对
        # 这条路径等于失效。
        resolution = await resolve_run_environment("test", ssh_session_id)
        schedule_environment = _schedule_environment(resolution)
        logger.info("schedule=%s 环境判定: %s（source=%s, host=%s）", sched["id"],
                    schedule_environment, resolution.source, resolution.host or "-")

        # 输出 token 上限不能设得等于/接近上下文上限，否则一旦带入输入就必然
        # 超过模型上下文窗口 → vLLM 返回 400，任务瞬时失败且无输出。
        # 此处钳制为上下文上限的一半，保留足够输出空间又不会触发 400。
        out_limit = int(model_cfg.get("max_tokens") or ctx_limit)
        safe_out = max(1, min(out_limit, ctx_limit // 2))
        rt = model_cfg.get("reasoning_tokens")
        # 审查修复：0 是合法配置值（settings 文档："0 表示使用 max_output_tokens"），
        # 原 `if rt else None` 把 0 塌成 None，而 contracts 里 None=不限制思考预算 →
        # 配 0 反而拿到无上限，与意图相反（interactive 路径 routes/agent.py:834 保留 0）。
        # 与相邻 temperature 的 _num_param(is not None) 同口径：仅未设置才回落 None。
        safe_reasoning = min(int(rt), safe_out) if rt is not None else None

        cfg = HarnessAgentConfig(
            max_iterations=_SCHEDULE_MAX_ITERATIONS,
            temperature=_num_param(model_cfg.get("temperature"), _DEFAULT_TEMPERATURE),
            # 与交互式运行同口径：定时任务读的也是模型行的 top_p，不再各通道一个行为
            top_p=_num_param(model_cfg.get("top_p"), _DEFAULT_TOP_P),
            max_tokens=safe_out,
            max_reasoning_tokens=safe_reasoning,
            enable_thinking=True,
            enable_tools=True,
            # 模型能力门：与交互式运行同口径（标记不支持的模型预判去 tools）
            supports_tool_calling=(
                bool(model_cfg["supports_tool_calling"])
                if model_cfg.get("supports_tool_calling") is not None else None
            ),
            # 备用模型回退：与主 run 链路同口径
            fallback_model_cfg=db.resolve_fallback_model_cfg(model_cfg),
            enable_intention_guide=False,
            enable_dynamic_budget=False,
        )
        conversation_id = _SCHEDULE_CONVERSATION_PREFIX + (sched["id"] or "")

        # T5：无人值守多主机只读 → parallel_fanout（永禁 plan_replan，其余保持原拓扑）
        from agent.intent_router import headless_readonly_route
        from agent.host_sessions import collect_host_session_map
        route_decision = await asyncio.to_thread(headless_readonly_route, prompt, ssh_session_id)
        host_session_map = (await collect_host_session_map(prompt, ssh_session_id) if route_decision else {})

        done_content = ""
        done_state = ""
        error_msg = ""
        try:
            async for ev in harness.run(
                task=prompt,
                conversation_id=conversation_id,
                ssh_session_id=ssh_session_id,
                environment=schedule_environment,
                # 主机限域授权的匹配维度：必须是连接配置里的 host，不是连接 ID
                target_host=resolution.host,
                host_session_map=host_session_map or None,
                route_decision=route_decision,
                system_prompt=system_prompt,
                history=[],
                memories=[],
                config=cfg,
                run_id=run_id,
            ):
                if ev.kind == "error":
                    # harness 内部错误（如 LLM 调用失败）不要让用户看到"无输出"，回传展示
                    error_msg = ((ev.payload or {}).get("message") or "") or error_msg
                elif ev.kind == "done":
                    payload = ev.payload or {}
                    done_content = payload.get("content", "") or done_content
                    # S7-01：driver 的 done 载荷一直带着终态，被丢的是消费端。
                    done_state = payload.get("state") or done_state
        finally:
            # 任务结束（含异常路径）关闭自动建立的 SSH 会话，释放连接资源
            if ssh_session_id:
                try:
                    await bridge.disconnect_ssh(ssh_session_id)
                    logger.info("schedule=%s 已关闭会话 %s", sched["id"], ssh_session_id)
                except Exception as e:
                    logger.warning(
                        "schedule=%s 关闭会话 %s 失败: %s",
                        sched["id"], ssh_session_id, e,
                    )
        from agent.run_cleanup import cleanup_terminal_safe_point
        await asyncio.to_thread(cleanup_terminal_safe_point, run_id, done_state or "failed")
        return done_content, error_msg, done_state, resolution.host

    @staticmethod
    async def _handle_inspection_verdict(sched: dict, report: str,
                                         resolved_host: str = "") -> None:
        """巡检判读后处理：解析 [巡检结论] 标记行，异常时沉淀巡检报告（方案 Phase 3）。

        降噪语义：只有异常才产生持久化痕迹 —— 正常巡检零噪音（不写记忆、不动
        last_abnormal_at），这是告警降噪的最小可行实现。缺标记按正常处理。
        报告落 global 作用域：会话 ID（ssh-N）跨进程回收且复用，host:{sid} 作用域
        对持久知识不可达、跨重启还会串机；主机标识写在标题与正文首行，检索可见。
        """
        verdict = _extract_inspect_verdict(report)
        if verdict is None or verdict[0] != "异常":
            return
        # 摘要独立截断：模型可能把长文本接在标记行冒号后（(.*)$ 全吞），
        # 不截断会绕过报告正文 4000 上限把结论行撑到数千字
        summary = (verdict[1] or "见报告正文")[:_INSPECT_SUMMARY_MAX_CHARS]
        # sched['target_host'] 是连接 ID（用户在下拉里选的是连接），直接当主机名写进
        # 长期记忆，标题就变成「巡检异常 conn-3f2a」—— 除了那个人，谁都看不懂，
        # 按主机检索也搜不到。优先用本次 run 反查到的真实主机名。
        host = ((resolved_host or "").strip()
                or (sched.get("target_host") or "").strip() or "未指定主机")
        name = (sched.get("name") or "").strip()
        ts = db._now()
        title = f"巡检异常 {host} {ts}" if not name or name == host else f"巡检异常 {name}({host}) {ts}"
        content = (
            f"[主机] {host}\n[任务] {name}\n[结论] {summary}\n[时间] {ts}\n\n"
            f"{report[:_INSPECT_REPORT_MAX_CHARS]}"
        )
        await asyncio.to_thread(
            mstore.add_memory,
            kind="inspection_report",
            content=content,
            scope="global",
            title=title[:80],
            source="schedule",
            importance=0.7,
        )
        await asyncio.to_thread(db.set_schedule_last_abnormal, sched["id"], ts)
        logger.warning("schedule=%s 巡检异常已沉淀: %s", sched["id"], title)
        # webhook 推送（方案 Phase 4）：沉淀之后独立执行，_notify_webhook 全程
        # 自吞异常，推送失败不影响已完成的沉淀与状态回写
        await _notify_webhook(f"[cKunAgentSSH 巡检异常] {title}\n{summary}")

    @staticmethod
    def _resolve_model() -> dict | None:
        """取默认模型（未掩码）供 Harness 调用。

        先 SSH 档再全局档，与 reconcile.py / spawn_subagent.py / terminal 同一口径：
        设置页的 ★ 说明写的就是「对话 / 终端 / 定时任务读的那档」，而这里此前只读
        全局 is_default —— 用户只勾了 ★ 没勾 ⊕ 时，定时巡检报「未配置默认模型」，
        或者跑在他以为已经让位给 ★ 的那条 ⊕ 模型上。
        """
        default = (
            db.get_default_model(SSH_MODE, mask_key=False)
            or db.get_default_model(None, mask_key=False)
        )
        if not default:
            return None
        mid = default.get("id") or default.get("model_id")
        if not mid:
            return default
        cfg = db.get_model_config(mid, mask_key=False)
        return cfg or default


# 全局单例
_engine: ScheduleEngine | None = None


def get_schedule_engine() -> ScheduleEngine:
    global _engine
    if _engine is None:
        _engine = ScheduleEngine()
    return _engine


# ── 时间工具 ───────────────────────────────────────────────────────────────────

def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def _local_tz() -> datetime.tzinfo:
    return datetime.now().astimezone().tzinfo


def _local_to_utc(y: int, mo: int, d: int, h: int, mi: int) -> datetime:
    local = datetime(y, mo, d, h, mi, tzinfo=_local_tz())
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _local_now(now_utc_naive: datetime) -> datetime:
    """UTC naive → 本地时区 aware datetime（daily/weekly/monthly 取「今天/本周/本月」的基准）。"""
    return now_utc_naive.replace(tzinfo=timezone.utc).astimezone(_local_tz())


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def compute_next_run(sched: dict, now: datetime | None = None) -> str:
    """按规则计算下一次执行时间（UTC naive 字符串，保证 > now）。

    语义（三类周期共用同一形态）：先算"最近一个目标时刻"（可能就在今天/
    本周/本月），未过则取之，已过则滚动到下一周期。旧实现 daily/weekly
    无条件从"明天/下周"起步、不与 now 比较 — 今天时刻还没到时也会晚一天
    （实测：daily 23:00 在 10:00 触发会算出明天 23:00）。
    """
    now = now or utcnow()
    st = sched.get("schedule_type") or "interval"
    if st == "interval":
        # 注意：interval_minutes 保留 `or 60` — 0 是危险值（每 tick 触发），
        # 落到 60 是安全方向（路由层另有 ge=1 校验）
        minutes = int(sched["interval_minutes"]) if sched.get("interval_minutes") else 60
        return _fmt(now + timedelta(minutes=minutes))

    # None 判定而非 `or`：0 是合法值（午夜 0 点）。旧实现 `time_hour or 9`
    # 会把 0 点任务静默挪到 9 点（路由校验 0<=hour<=23 明确允许 0）。
    h = int(sched["time_hour"]) if sched.get("time_hour") is not None else 9
    mi = int(sched["time_minute"]) if sched.get("time_minute") is not None else 0

    if st == "daily":
        # 审查R2修复：原实现以 UTC 日期当「今天」且只滚动一次 — UTC+8 下本地
        # 午夜窗口（00:00–07:59）内算出的 next_run 是过去时刻，落库即到期，
        # _tick_once 每 30s 重复触发同一个定时任务（headless run + SSH 执行
        # 反复开跑）。基准改为本地日期，并用 while 滚动兜底保证 > now。
        ld = _local_now(now).date()
        while True:
            cand = _local_to_utc(ld.year, ld.month, ld.day, h, mi)
            if cand > now:
                return _fmt(cand)
            ld += timedelta(days=1)

    if st == "weekly":
        target = int(sched["weekday"]) if sched.get("weekday") is not None else 0  # 0=周一
        ld = _local_now(now).date()
        ld += timedelta(days=(target - ld.weekday()) % 7)
        while True:
            cand = _local_to_utc(ld.year, ld.month, ld.day, h, mi)
            if cand > now:
                return _fmt(cand)
            ld += timedelta(days=7)

    if st == "monthly":
        dom = int(sched["day_of_month"]) if sched.get("day_of_month") is not None else 1
        local = _local_now(now)
        y, mo = local.year, local.month
        while True:
            last = calendar.monthrange(y, mo)[1]
            cand = _local_to_utc(y, mo, min(dom, last), h, mi)
            if cand > now:
                return _fmt(cand)
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)

    return _fmt(now + timedelta(hours=1))


def _schedule_environment(resolution: EnvironmentResolution) -> str:
    """定时任务本次运行的环境标签。

    主机连接配置说了算（与交互式 /agent/run 同源）；查不到主机配置时按 prod
    保守执行 —— 定时任务无人值守，没有「用户在场兜底」这一层，而「客户端声明的
    test」在这里没有任何可信度（调用方传的 requested 只是查询基线，不代表声称）。
    这条兜底与原先硬编码 prod 同姿态，不会放宽任何判定。
    """
    if resolution.source == "connection":
        return resolution.effective
    return "prod"


def _build_schedule_system_prompt(sched: dict, identity_section: str = "") -> str:
    parts = []
    # S7-02 的守卫段先落：它只读 sched，不碰 import 与时钟，所以不该被下面那段
    # 「可选上下文」的失败一起吞掉（原先整块包在一个 try/except: pass 里，
    # `_current_time_str()` 或 prompts 导入一失败，连「本次没有 SSH 会话」这句都消失，
    # 于是模型逐个试远程工具、全数撞上 fail-closed，报告读起来像一次莫名其妙的失败）。
    if not (sched.get("target_host") or "").strip():
        parts.append(
            "[执行环境] 本次任务未指定目标主机，因此没有可用的 SSH 会话。"
            "不要调用任何远程工具（shell_exec / job_run / service_manage / "
            "log_read 等一律以「缺少 SSH 会话」失败）；请只基于本地可得的信息"
            "完成任务，并在报告开头写明本次没有可连接的目标主机。"
        )
    try:
        from prompts import BASE_IDENTITY_PROMPT, _current_time_str
        parts.append(f"[系统时间] 当前时间：{_current_time_str()}。")
        parts.append(BASE_IDENTITY_PROMPT)
    except Exception as e:
        # 降级可以，但必须留痕：这段丢的是时区/模式上下文，出问题时该能在日志里看到
        logger.warning("定时任务系统提示词的上下文段构建失败，已降级 (schedule=%s): %s",
                       sched.get("sid") or sched.get("name") or "?", e)
    # 专家身份段紧随中性基础身份（与交互路径同序）；空串不追加任何字节
    if identity_section:
        parts.append(identity_section)
    parts.append(
        "你现在以「定时任务」方式自动执行。请独立完成给定任务，"
        "并输出结构化中文报告：先给总体结论，再用 ## 二级标题分节说明发现的问题、"
        "已执行的操作与后续建议。"
    )
    if _is_inspection_task(sched):
        # 巡检判读约定（方案 Phase 3）：模型只在报告末尾多输出一行标记，
        # 后处理正则提取，判读零新增 LLM 调用
        parts.append(_INSPECT_VERDICT_HINT)
    parts.append("请以只读、安全的操作为主，涉及破坏性操作时先说明计划再执行。")
    return "\n\n".join(parts)