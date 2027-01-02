"""
Harness — 驾驭装备总成

组装所有组件，提供 run() 入口。

组件注入顺序：
1. LLMClient（必需）
2. ToolRegistry（必需）
3. Reins（策略层，默认注册 5 个内置拦截器）
4. Saddle（工具执行，包装 ToolRegistry）
5. Stirrups（错误恢复，包装 LLMClient）
6. Bridle（输入组装）
7. TelemetryBus（事件总线）
8. CostTracker（成本追踪）
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, AsyncIterator, Optional

from .contracts import (
    AgentConfig,
    LLMClient,
    RunContext,
    TraceEvent,
)
from .telemetry import TelemetryBus
from .driver import Driver
from .bridle import Bridle, CompressionConfig
from .reins import create_default_reins
from .reins.plan_mode import MODE_KEY as PERMISSION_MODE_KEY
from .reins.core import AWAIT_APPROVAL_KEY
from .saddle import Saddle, Sandbox, UndoBuilder
from .stirrups import Stirrups

logger = logging.getLogger(__name__)

# [TRACE] 日志节流窗口（秒）。content/reasoning 等常规事件逐 chunk 产生，
# 若每条都打 debug 日志会在 DEBUG 级别刷屏（原注释"避免日志爆炸"并未真正实现）。
# 关键事件（error/warning/需人工/需授权）直通不节流，节流放行时带 suppressed=N
# 说明本窗口吞掉了多少条，不静默丢事件。单测可 monkeypatch 本常量。
_TRACE_LOG_WINDOW_S = 0.25


@dataclass
class HarnessConfig:
    """Harness 配置"""
    # LLM 配置
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    # 上下文窗口
    max_context_tokens: int = 16384
    compression: CompressionConfig = field(default_factory=CompressionConfig)


class Harness:
    """
    驾驭装备总成

    用法：
        harness = Harness(config)
        harness.assemble(llm_client, tool_registry)
        async for event in harness.run(task, mode, **opts):
            handle(event)
    """

    def __init__(self, config: HarnessConfig) -> None:
        self.config = config
        self.telemetry = TelemetryBus()
        self.bridle = Bridle(
            max_context_tokens=config.max_context_tokens,
            config=config.compression,
        )
        self.reins = create_default_reins()
        self.driver = Driver()
        self.cost_tracker: Any = None  # 由 assemble 注入
        self._llm_client: Optional[LLMClient] = None
        self._tool_registry: Any = None
        self._saddle: Optional[Saddle] = None
        self._stirrups: Optional[Stirrups] = None
        self._assembled = False
        # 流式 chunk 事件队列：StreamLLMClient 在 LLM 调用期间把逐 token 事件放到这里，
        # Harness.run 统一与 Driver 事件合并后 yield 给调用方。
        self._chunk_queue: Optional[asyncio.Queue[TraceEvent]] = None

    def assemble(
        self,
        llm_client: LLMClient,
        tool_registry: Any,
        cost_tracker: Any = None,
    ) -> None:
        """
        组装阶段 — 注入依赖，建立组件间连接

        Args:
            llm_client: LLM 客户端（实现 LLMClient 协议）
            tool_registry: 工具注册表（实现 ToolRegistry 协议）
            cost_tracker: 成本追踪器（原 agent.cost_tracker.CostTracker）
        """
        self._llm_client = llm_client
        self._tool_registry = tool_registry
        self.cost_tracker = cost_tracker

        # Saddle 包装 ToolRegistry
        self._saddle = Saddle(
            registry=tool_registry,
            sandbox=Sandbox(),
            undo_builder=UndoBuilder(),
        )

        # Stirrups 包装 LLMClient
        self._stirrups = Stirrups(llm_client=llm_client)
        # 注入压缩回调
        self._stirrups.set_compress_callback(self.bridle.compress)
        # P1 生成式滚动摘要：同一 LLMClient 兼任摘要器（失败静默降级抽取式）
        self.bridle.set_summarizer(llm_client)
        # 审查修复：压缩后按 ctx 重建消息 — 压缩只更新 ctx，Stirrups.call_llm
        # 持有的 messages 快照不随之缩小，不重建则上下文超限重试必然再次 400
        self._stirrups.set_messages_rebuilder(self.bridle.assemble)

        # 如果是 StreamLLMClient，注入 token 回调与 chunk 流式回调
        from .llm_client import StreamLLMClient
        if isinstance(llm_client, StreamLLMClient):
            if cost_tracker:
                llm_client.set_token_callback(
                    lambda p, c: cost_tracker.record_llm_call(p, c)
                )
            # 把 LLM 逐 token 输出放到 chunk 队列，由 Harness.run 统一 yield 给前端
            async def emit_chunk(content_delta: str, reasoning_delta: str) -> None:
                if not self._chunk_queue:
                    return
                if content_delta:
                    await self._chunk_queue.put(TraceEvent(
                        kind="content",
                        source="llm_client",
                        run_id="",
                        payload={"content": content_delta},
                    ))
                if reasoning_delta:
                    await self._chunk_queue.put(TraceEvent(
                        kind="reasoning",
                        source="llm_client",
                        run_id="",
                        payload={"reasoning": reasoning_delta},
                    ))
            llm_client.set_chunk_callback(emit_chunk)

        self._assembled = True
        logger.info("Harness 组装完成")

    @property
    def saddle(self) -> Saddle:
        if not self._saddle:
            raise RuntimeError("Harness 未 assemble，saddle 不可用")
        return self._saddle

    @property
    def stirrups(self) -> Stirrups:
        if not self._stirrups:
            raise RuntimeError("Harness 未 assemble，stirrups 不可用")
        return self._stirrups

    def _make_fallback_switch(
        self,
        config: AgentConfig,
        ctx: RunContext,
        emit_event,
    ):
        """按本 run 的备用模型配置装配切换回调（M9-3）。

        返回 None 表示本 run 不启用回退。切换动作：构建备用 StreamLLMClient →
        迁移 token/chunk 回调（不迁移则成本静默归零、前端再也收不到任何字）→
        换 Stirrups/Bridle 的客户端引用 → 更新 ctx.llm_model → 发 warning 事件
        （payload 带 code=model_fallback 与 from/to，前端按 warning 渲染零协议改动）。
        """
        fb = config.fallback_model_cfg
        if not fb or not (fb.get("base_url") or "").strip():
            return None
        fb_model = fb.get("model_id") or fb.get("id") or ""
        primary_model = ctx.llm_model

        async def switch(run_ctx: RunContext) -> None:
            from .llm_client import StreamLLMClient

            fb_key = fb.get("api_key") or ""
            if not fb_key:
                raise RuntimeError(
                    f"备用模型 {fb_model} 的 api_key 不可用（未配置或信封解密失败）")
            new_client = StreamLLMClient(base_url=fb["base_url"], api_key=fb_key)
            if self.cost_tracker is not None:
                new_client.set_token_callback(
                    lambda p, c: self.cost_tracker.record_llm_call(p, c))
            primary = self._llm_client
            # 回调迁移走鸭子类型（主客户端是 StreamLLMClient，测试替身可能不是；
            # 只要有 _on_chunk 就迁移，保证流式不断）
            primary_chunk = getattr(primary, "_on_chunk", None)
            if primary_chunk is not None:
                new_client.set_chunk_callback(primary_chunk)
            self._llm_client = new_client
            self.stirrups.llm_client = new_client
            # 上下文压缩的摘要器同换：主端点已死，摘要继续打主端点只会再挂
            self.bridle.set_summarizer(new_client)
            # 成本记账切到备用模型口径（按新模型计价）；字段缺失/异常不阻断切换
            try:
                if self.cost_tracker is not None and fb_model:
                    self.cost_tracker.model_id = fb_model
            except Exception as e:
                logger.warning("成本追踪器切换模型口径失败（继续按主模型计价）: %s", e)
            run_ctx.llm_model = fb_model
            await emit_event(TraceEvent(
                kind="warning",
                source="harness",
                run_id=run_ctx.run_id,
                payload={
                    "message": f"主模型连续失败，已切换备用模型 {fb_model}",
                    "code": "model_fallback",
                    "from": primary_model,
                    "to": fb_model,
                },
            ))

        return switch

    async def run(
        self,
        task: str,
        conversation_id: str = "",
        ssh_session_id: Optional[str] = None,
        environment: str = "test",
        environment_source: str = "",
        target_host: str = "",
        host_session_map: Optional[dict[str, str]] = None,
        route_decision: Optional[dict] = None,
        enable_visible_terminal: bool = False,
        system_prompt: str = "",
        history: Optional[list[dict[str, str]]] = None,
        memories: Optional[list[str]] = None,
        config: Optional[AgentConfig] = None,
        run_id: Optional[str] = None,
        skill_ids: Optional[list[str]] = None,
        auto_skill_match: bool = True,
        permission_mode: str = "normal",
        requested_permission_mode: str = "",
        plan_intent: bool = False,
        plan_active_turn: bool = False,
        execute_plan_id: str = "",
        await_approval: bool = False,
        expert_skill_ids: Optional[list[str]] = None,
        memory_scopes: Optional[list[str]] = None,
        # 视觉多模态：image_url 内容块（路由层从上传副本构造好）。None = 纯文本。
        images: Optional[list] = None,
        # 挂起恢复：run_checkpoints.load_checkpoint() 的返回值。提供时跳过首条
        # 任务消息追加，messages/iteration 从快照回填，driver 从待确认轮重放。
        resume_checkpoint: Optional[dict] = None,
        # 完整运行安全点：恢复消息、状态、原预算与累计成本，不重放已闭合工具。
        resume_safe_point: Optional[dict] = None,
        # 路由侧 system_prompt 段偏移清单（只进轨迹 input 快照，不进模型提示词）
        system_prompt_manifest: Optional[list[dict]] = None,
    ) -> AsyncIterator[TraceEvent]:
        """
        主入口 — yield TraceEvent

        调用方（routes/agent.py）订阅 telemetry bus + 转发 driver 产出的事件。

        Args:
            run_id: 可选 run_id（与 DB 记录保持一致）；不传则自动生成
            skill_ids: 前端显式选择的技能 ID 列表，由 SkillRein 在 AGENT_START 注入
            permission_mode: 权限模式，"normal" | "auto" | "plan"。"plan" 会激活
                reins.plan_mode 的只读强制（写工具与写命令一律拒绝）；"auto" 会激活
                reins.auto_approve —— 弹审批卡前先让模型裁决一次，裁不过照旧弹卡。
                默认 "normal"，既有调用方不传时行为与本参数引入前完全一致。
            environment_source: 环境标签的判定来源（agent.environment_policy 的
                source 值）。只用于展示与取证：审批卡上多一行「这个环境是谁判的」，
                不参与任何授权判定。不传时卡片不显示该行。
            target_host: 本次 run 的目标主机（服务端从连接配置反查）。主机限域
                授权（allowlist 里的 `@host|key`）按它匹配 —— 不传时空串，
                只命中全局条目，与写入端「host 为空则落全局条目」对称。
            await_approval: 交互式 run 标志。True 时 Driver 在弹出审批卡后**真的
                停住**等用户点击（见 reins.approval_wait），醒来重判一次 —— 批准
                则直接执行本次调用，不再依赖模型重发；拒绝则走「曾被用户拒绝」。
                默认 False（定时任务等无人值守入口不传）：没人可点卡片时等下去
                就是挂死，因此保持与引入之前完全一致的「拦截即返回」行为。
        """
        if not self._assembled:
            raise RuntimeError("Harness 未 assemble，请先调用 assemble()")

        # 每个 run 清空 [TRACE] 节流状态，避免跨 run 内存增长/窗口串味。
        self._trace_log_last: dict[tuple[str, str], float] = {}
        self._trace_log_suppressed: dict[tuple[str, str], int] = {}

        # H13 修复 A2：注册日志订阅者（让 TelemetryBus.subscribe 不再是死代码）
        # 用途：把所有 TraceEvent 转为结构化日志，便于离线分析/调试
        # 原实现 TelemetryBus.subscribe/emit 已实现但生产路径零订阅者
        if not getattr(self, "_log_subscriber_registered", False):
            # 关键事件（错误/告警/需人工/需授权）直通 info，永不节流 —— 它们正是
            # 排查现场最需要的信号，漏一条都可能误判。其余常规事件按 (run_id, kind)
            # 时间窗节流：窗口内只记首条并累计，下一条放行时补报 suppressed=N，
            # 既不刷屏也不静默丢总量。窗口/计数状态在每次 run() 开头清空。
            _critical = ("error", "warning", "human_help_needed", "permission_needed")

            def _log_subscriber(event: TraceEvent) -> None:
                if event.kind in _critical:
                    logger.info(
                        "[TRACE] run=%s kind=%s iter=%d source=%s payload_keys=%s",
                        event.run_id, event.kind, event.iteration, event.source,
                        list(event.payload.keys()) if event.payload else [],
                    )
                    return

                key = (event.run_id, event.kind)
                now = time.monotonic()
                last = self._trace_log_last.get(key)
                if last is not None and now - last < _TRACE_LOG_WINDOW_S:
                    self._trace_log_suppressed[key] = self._trace_log_suppressed.get(key, 0) + 1
                    return
                suppressed = self._trace_log_suppressed.pop(key, 0)
                self._trace_log_last[key] = now
                logger.debug(
                    "[TRACE] run=%s kind=%s iter=%d source=%s suppressed=%d",
                    event.run_id, event.kind, event.iteration, event.source, suppressed,
                )

            self.telemetry.subscribe(_log_subscriber)
            self._log_subscriber_registered = True

        # 用实际 run 配置重新初始化 reins（保证 DynamicBudgetRein 的参数正确）
        # create_default_reins 用 run 的 config 而非 Harness 构造时的默认 config
        # 传入 saddle：PermissionGate 从 ToolRegistry 读取 ToolMeta（单一数据源）
        if resume_safe_point is not None and resume_checkpoint is not None:
            raise ValueError("完整安全点与澄清快照不能同时恢复")
        if resume_safe_point is not None:
            from dataclasses import fields
            from .safe_point import SafePoint, validate_message_pairs
            from .contracts import State as _State
            if str(resume_safe_point.get("run_id") or "") != str(run_id or ""):
                raise ValueError("完整安全点与 run_id 不匹配")
            config_data = dict(resume_safe_point.get("config") or {})
            config_data["fallback_model_cfg"] = None
            allowed = {item.name for item in fields(AgentConfig)}
            actual_config = AgentConfig(**{
                key: value for key, value in config_data.items() if key in allowed
            })
            validate_message_pairs(list(resume_safe_point.get("messages") or []))
        else:
            actual_config = config or AgentConfig()
        self.reins = create_default_reins(
            config=actual_config,
            saddle=self._saddle,
        )

        # goal/plan 进度 Rein：有会话即注册（无 goal/plan 时返回空决策，零副作用）
        # 快照 / 增量 / 步骤上下文三个挂点。刻意不进 defaults.py 默认装配清单
        # （test_plan_mode 钉住默认优先级与零差异语义），且三个 Rein 永不拦截、
        # 事件只走 decision.events —— 注册与否对既有运行零影响。
        # 注册失败只降级（无进度事件），绝不拖垮 run。
        if conversation_id:
            from agent.harness.reins.goal_plan import (
                GoalPlanDeltaRein, GoalPlanSnapshotRein, GoalPlanStepContextRein,
            )
            self.reins.register(GoalPlanSnapshotRein())
            self.reins.register(GoalPlanDeltaRein())
            self.reins.register(GoalPlanStepContextRein())

        # 构建 RunContext
        ctx = RunContext.new(
            task=task,
            conversation_id=conversation_id,
            ssh_session_id=ssh_session_id,
            environment=environment,
            visible_terminal=enable_visible_terminal,
            system_prompt=system_prompt,
            history=history or [],
            memories=memories or [],
            config=actual_config,
            skill_ids=skill_ids or [],
            auto_skill_match=auto_skill_match,
        )
        # 如果调用方指定 run_id，覆盖自动生成的
        if run_id:
            ctx.run_id = run_id
        if resume_safe_point is not None:
            ctx.task = str(resume_safe_point.get("task") or "")
            ctx.conversation_id = str(resume_safe_point.get("conversation_id") or "")
            ctx.ssh_session_id = str(resume_safe_point.get("ssh_session_id") or "")
            ctx.environment = str(resume_safe_point.get("environment") or "test")
            ctx.visible_terminal = bool(resume_safe_point.get("visible_terminal"))
            ctx.system_prompt = str(resume_safe_point.get("system_prompt") or "")
            ctx.history = list(resume_safe_point.get("history") or [])
            ctx.memories = list(resume_safe_point.get("memories") or [])
            ctx.skill_ids = list(resume_safe_point.get("skill_ids") or [])
            ctx.auto_skill_match = bool(resume_safe_point.get("auto_skill_match", True))
        # 注入 LLM 配置
        ctx.llm_base_url = self.config.base_url
        ctx.llm_api_key = self.config.api_key
        ctx.llm_model = self.config.model

        # 审查 MINOR：per-run saddle 引用。PermissionGate 是进程级单例，
        # 其 saddle 字段会被后启动的并发 run 覆盖；拦截器改从 ctx.metadata 读取
        # 当前 run 的 Saddle，避免查错 ToolRegistry 误判"工具未注册"。
        # 专家策略（可选）：None = 不干预，语义与引入前完全一致。
        # 技能允许集供 SkillRein 过滤触发词自动匹配；记忆 scope 由 Saddle 透传给
        # ToolContext，让预检索与 memory_search 工具读同一份范围。
        if expert_skill_ids is not None:
            ctx.metadata["expert_skill_ids"] = list(expert_skill_ids)
        if memory_scopes is not None:
            ctx.metadata["memory_scopes"] = list(memory_scopes)
        if system_prompt_manifest:
            ctx.metadata["system_prompt_manifest"] = [
                dict(m) for m in system_prompt_manifest if isinstance(m, dict)
            ]
        ctx.metadata["saddle"] = self._saddle
        ctx.metadata["available_tool_names"] = list(self._saddle.registry.names())
        from .operation_ledger import ledger_for_run
        import db._conn as _conn_mod
        run_ledger = ledger_for_run(
            enabled=actual_config.operation_ledger_enabled,
            db_path=str(getattr(_conn_mod, "_db_path", "")),
        )
        if run_ledger is not None:
            ctx.metadata["operation_ledger"] = run_ledger
        from .safe_point import safe_point_for_run
        run_safe_point = safe_point_for_run(
            enabled=actual_config.safe_point_enabled, db_path=str(getattr(_conn_mod, "_db_path", "")),
        )
        if run_safe_point is not None:
            ctx.metadata["safe_point"] = run_safe_point
        # 侦察子 Agent 的治理通道：spawn_subagent 在自己的轻量 ReAct 循环里执行
        # 只读观测工具，PRE/POST 检查与 Saddle 执行必须复用主 run 的同一套拦截器
        # 实例（PermissionGate 进程单例 + FilesystemGuard 内容级判定 + AuditLogger
        # 审计链）—— 经 ToolContext.governance 透传给工具，不复制第二套判定。
        # run_metadata 共享引用供 Worker 工具继承 permission_mode / target_host
        ctx.metadata["governance"] = SimpleNamespace(
            reins=self.reins, saddle=self._saddle, run_metadata=ctx.metadata)
        # 环境标签的判定来源（服务端按连接配置判定 / 客户端声明未核实）。
        # 与 saddle 同属 per-run 元数据：审批卡片的展示字段据此如实标注，
        # 让审批人看得见「这个 test 是不是服务端核实过的」。
        if environment_source:
            ctx.metadata["environment_source"] = environment_source
        # 目标主机：主机限域授权的匹配维度（见 reins.gate 的 @host| 条目）。
        # 与 environment_source 同属「服务端反查结果」，不信任客户端字段。
        if target_host:
            ctx.metadata["target_host"] = target_host
        # 多主机只读扇出映射：host -> 已在线 ssh_session_id（仅交互式多机任务由路由层采集）。
        # 只供 parallel_fanout 预扇出按机派单；未绑定的主机由策略层如实列为「未探测」。
        if host_session_map:
            ctx.metadata["host_session_map"] = {
                str(h).strip(): str(s).strip()
                for h, s in dict(host_session_map).items()
                if str(h).strip() and str(s).strip()
            }
        # 无人值守只读扇出（T5）：仅显式传入合法 route_decision 才启用策略分叉；
        # 交互式 run 的 route_decision 由 Driver 内 apply_initial_intention 写入，不传本参数。
        if route_decision and str(route_decision.get("strategy") or ""):
            ctx.metadata["route_decision"] = dict(route_decision)
            ctx.metadata.setdefault("route_switch_count", 0)
        # 交互式 run：审批卡片弹出后 Driver 阻塞等用户点击（见 reins.approval_wait）。
        # 只有 routes/agent.py 的 /agent/run 会置位；定时任务、测试等无人值守入口
        # 不传 ⇒ 不阻塞，行为与引入之前一致。
        if await_approval:
            ctx.metadata[AWAIT_APPROVAL_KEY] = True
        # 权限模式（per-run，与 saddle / emit_event 同属 ctx.metadata）。
        # reins.plan_mode 的两个拦截器读它决定是否启用只读强制；reins.auto_approve
        # 读它决定是否让 LLM 代审；这里是**唯一**的写入点 —— 默认 "normal" 保证
        # 既有调用方不传时零行为变化。
        # 值域应由 routes 层的 Pydantic Literal 限定为 normal|auto|plan；此处只做归一化
        # 并对越界值留痕。刻意**不把未知值当 plan/auto**：unknown → normal 会让"以为开了
        # 计划模式/自动审批"与"实际按手动执行"之间出现静默落差。故告警必须显式，
        # 方便定位拼写错误。
        _pm = str(permission_mode or "normal").strip().lower()
        if _pm not in ("normal", "auto", "plan"):
            logger.warning(
                "未知 permission_mode=%r，按 normal 处理（值域应为 normal|auto|plan）",
                permission_mode,
            )
            _pm = "normal"
        ctx.metadata[PERMISSION_MODE_KEY] = _pm
        ctx.metadata["requested_permission_mode"] = requested_permission_mode or _pm
        if plan_intent:
            ctx.metadata["plan_intent"] = True
            ctx.metadata["plan_requires_confirmation"] = True
        if plan_active_turn or execute_plan_id:
            ctx.metadata["plan_active_turn"] = True
            if execute_plan_id:
                ctx.metadata["execute_plan_id"] = execute_plan_id
        ctx.metadata.setdefault("_current_step_no", 0)
        # goal/plan per-run 指针缓存（M1 结构化重构）：真值恒在 SQLite，这里只填
        # completion guard 与 driver 收尾锚消费的兼容快照（_goal_text 等）。
        # load_goal_plan_state 内部已降级不抛；万一填充失败，driver 收尾会兜底读库。
        if conversation_id:
            try:
                from routes._goal_plan_setup import fill_run_metadata, load_goal_plan_state
                fill_run_metadata(ctx.metadata, load_goal_plan_state(conversation_id))
            except Exception as e:  # 注入/自检增强降级，不影响 run 本体
                logger.warning("goal/plan metadata 填充失败（收尾将兜底读库）: %s", e)
        # 审批卡片的"迟到增益"通道：拦截器在卡片发出后异步补发事件（如命令的
        # LLM 后果解释），无法从 ReinsDecision.events 返回值搭车，需要主动向
        # chunk 队列投递。run 终态把 _chunk_queue 置 None（见下方 finally），
        # 届时投递自动成为 no-op —— 卡片已消失/已授权的迟到事件天然被丢弃。
        async def emit_event(event: TraceEvent) -> None:
            if self._chunk_queue is not None:
                await self._chunk_queue.put(event)
        ctx.metadata["emit_event"] = emit_event
        # 备用模型回退（M9-3）：主模型 TRANSIENT 重试耗尽时切备用（每 run 一次）。
        # 切换回调在此处按本 run 的配置装配；未配置备用时显式置 None，防上一 run
        # 的闭包经 Stirrups 实例泄漏到本 run。
        self.stirrups.set_fallback_switch(
            self._make_fallback_switch(actual_config, ctx, emit_event))
        # C-review M10：注入 per-run 成本追踪器，CostBudgetRein 熔断读取实时累计
        # （ctx.metadata 是 per-run dict，不受并发 run 影响）
        if self.cost_tracker is not None:
            ctx.metadata["cost_tracker"] = self.cost_tracker
        # 视觉多模态：per-run 注入 Stirrups（LLM 请求边界才并入消息，见 llm_client）。
        # 显式覆盖而非追加 —— 同一 harness 实例被复用时上一 run 的图片不得泄漏。
        self.stirrups.images = list(images) if images else None

        # ── 完整安全点恢复 ──
        # 运行时服务一律重新装配；快照只回填可序列化业务状态。
        if resume_safe_point is not None:
            loaded = await SafePoint.load(ctx.run_id)
            if loaded is None:
                raise RuntimeError("完整运行安全点已丢失")
            disk_payload, writer = loaded
            if disk_payload != resume_safe_point:
                raise RuntimeError("完整运行安全点已变化，请重新对账")
            ctx.messages = list(resume_safe_point.get("messages") or [])
            ctx.messages.append({
                "role": "user",
                "content": (
                    "[系统] 运行已从持久安全点恢复。请先依据已有消息、工具结果和当前目标"
                    "重新规划剩余步骤；不要重复已确认成功的副作用，不要假设未知操作已执行。"
                    "继续遵守原审批与预算约束。"
                ),
            })
            ctx.iteration = int(resume_safe_point.get("iteration") or 0)
            ctx.state = _State(str(resume_safe_point.get("state") or "init"))
            ctx.state_history = list(resume_safe_point.get("state_history") or [])
            ctx.tool_calls_log = list(resume_safe_point.get("tool_calls_log") or [])
            ctx.warnings = list(resume_safe_point.get("warnings") or [])
            ctx.errors = list(resume_safe_point.get("errors") or [])
            # 回滚栈随安全点恢复：不重建的话，崩溃前已成功的写操作在恢复后的 run 里
            # 失去回滚记录（FAILED 自动回滚与收尾一键回滚都只覆盖恢复后的操作）。
            from .safe_point import restore_undo_stack
            ctx.undo_stack = restore_undo_stack(resume_safe_point)
            ctx.metadata.update(resume_safe_point.get("metadata") or {})
            ctx.metadata["safe_point"] = writer
            ctx.metadata["operation_ledger"] = run_ledger
            ctx.metadata["saddle"] = self._saddle
            ctx.metadata["governance"] = SimpleNamespace(
                reins=self.reins, saddle=self._saddle, run_metadata=ctx.metadata)
            ctx.metadata["emit_event"] = emit_event
            if self.cost_tracker is not None:
                ctx.metadata["cost_tracker"] = self.cost_tracker
                snapshot = resume_safe_point.get("metadata", {}).get("cost_snapshot") or {}
                self.cost_tracker.prompt_tokens = max(0, int(snapshot.get("prompt_tokens") or 0))
                self.cost_tracker.completion_tokens = max(0, int(snapshot.get("completion_tokens") or 0))
                self.cost_tracker.tool_call_count = max(0, int(snapshot.get("tool_call_count") or 0))
                self.cost_tracker.llm_call_count = max(0, int(snapshot.get("llm_call_count") or 0))
                self.cost_tracker.tool_duration_ms = max(0, int(snapshot.get("tool_duration_ms") or 0))
            ctx.metadata["recovered_run"] = True
            max_wall = getattr(ctx.config, "max_wall_clock_s", 0) or 0
            if max_wall > 0:
                started_unix = float(resume_safe_point.get("run_started_unix_s") or 0)
                elapsed = max(0.0, time.time() - started_unix) if started_unix else max_wall
                ctx.metadata["run_started_mono"] = time.monotonic() - elapsed
            logger.info("恢复完整运行安全点 run=%s iteration=%s", ctx.run_id, ctx.iteration)
        elif resume_checkpoint is not None:
            ck = resume_checkpoint
            ctx.messages = list(ck.get("messages") or [])
            ctx.iteration = int(ck.get("iteration") or 0)
            _ck_pending = ck.get("pending") or {}
            ctx.metadata["resume_round"] = {
                "calls": list(_ck_pending.get("round_calls") or []),
                "start_index": int(_ck_pending.get("start_index") or 0),
                "tool_call_id": str(_ck_pending.get("tool_call_id") or ""),
            }
            logger.info(
                "恢复挂起 run=%s iteration=%s 待重放调用=%d（起点 %d）",
                ctx.run_id, ctx.iteration, len(ctx.metadata["resume_round"]["calls"]),
                ctx.metadata["resume_round"]["start_index"],
            )
        else:
            # 首条消息：用户任务
            ctx.messages.append({"role": "user", "content": task})

        # 运行 Driver，并把 LLM 流式 chunk 事件与 Driver 事件合并后统一 yield
        self._chunk_queue = asyncio.Queue()
        driver_task: asyncio.Task | None = None

        # 新轨迹（Trace-Span-Event）旁路观测：fail-open，不改写任何事件与 SSE 契约
        from agent_trace import runtime as _trace_rt
        _trace_rt.on_harness_start(ctx)

        async def _driver_pump() -> None:
            try:
                async for event in self.driver.drive(ctx, self):
                    if self._chunk_queue is not None:
                        await self._chunk_queue.put(event)
            finally:
                # 用 None 作为结束信号，让主循环的 queue.get() 能安全退出
                if self._chunk_queue is not None:
                    await self._chunk_queue.put(None)

        try:
            driver_task = asyncio.create_task(_driver_pump())
            while True:
                if self._chunk_queue is None:
                    break
                event = await self._chunk_queue.get()
                if event is None:
                    break
                _trace_rt.on_harness_event(ctx, event)
                yield event
        finally:
            _trace_rt.on_harness_end(ctx)
            self._chunk_queue = None
            if driver_task and not driver_task.done():
                driver_task.cancel()
                try:
                    await driver_task
                except asyncio.CancelledError:
                    pass
            # driver 异常会在 task 结束时抛出（通过 asyncio.gather 机制被事件循环记录），
            # 但这里主循环已经消费完所有事件；为保险起见检查一次结果
            if driver_task and driver_task.done() and not driver_task.cancelled():
                exc = driver_task.exception()
                if exc:
                    raise exc
