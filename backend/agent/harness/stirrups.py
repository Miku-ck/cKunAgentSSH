"""
Stirrups — 马镫

错误恢复 + LLM 重试 + 操作回滚

迁移自原 error_recovery.py，扩展：
- LLM 调用包装（含分类重试 + 上下文压缩触发）
- 工具错误分类反馈
- Undo 回滚执行
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from .contracts import ErrorType, LLMOutput, RunContext, UndoAction

logger = logging.getLogger(__name__)


class ErrorClassifier:
    """错误分类器 — 迁移自 error_recovery.py"""

    @staticmethod
    def classify_tool_error(
        error: str, tool_name: str = "", error_kind: Optional[str] = None,
    ) -> ErrorType:
        # 执行边界已标注类型时直接采信；文案可能含「connection」「超时」等词但语义
        # 完全不同（正常输出片段/reasoning），不能再靠关键字反推。
        if error_kind:
            try:
                return ErrorType(error_kind)
            except ValueError:
                logger.debug("未知 error_kind=%r，回退关键字判定", error_kind)
        error_lower = error.lower()
        # 瞬时（H13 修复 B7：扩充中文标记）
        transient_markers = [
            "timeout", "timed out", "connection", "temporarily", "503", "502", "reset",
            "超时", "连接", "暂时", "重试",  # 中文
        ]
        if any(m in error_lower for m in transient_markers):
            return ErrorType.TRANSIENT
        # 权限
        forbidden_markers = [
            "forbidden", "permission", "intercepted",
            "拦截", "权限", "禁止", "未授权",  # 中文
        ]
        if any(m in error_lower for m in forbidden_markers):
            return ErrorType.FORBIDDEN
        # 致命
        fatal_markers = [
            "crash", "segfault", "database", "sqlite", "disk full",
            "崩溃", "磁盘满", "数据库错误",  # 中文
        ]
        if any(m in error_lower for m in fatal_markers):
            return ErrorType.FATAL
        return ErrorType.INVALID_ARGS

    @staticmethod
    def classify_llm_error(error: str) -> ErrorType:
        error_lower = error.lower()
        # 上下文超限 → 触发压缩（H13 修复 B7：扩充中文标记）
        if "context length" in error_lower or "maximum context" in error_lower or "上下文超限" in error or "上下文长度" in error:
            return ErrorType.INVALID_ARGS
        # 服务不可用 / 网络瞬时错误（H13 修复 B7：扩充中文标记）
        # 注意：connection/连接 必须放这里，否则会被归为 FATAL 导致不重试直接失败
        transient_markers = [
            "503", "overloaded", "rate limit", "服务不可用", "限流",
            "connection", "connect", "timeout", "timed out", "reset", "refused",
            "连接", "超时", "重置", "拒绝",
        ]
        if any(m in error_lower for m in transient_markers):
            return ErrorType.TRANSIENT
        return ErrorType.FATAL


def build_error_feedback(error: str, tool_name: str, error_type: ErrorType) -> str:
    """为 LLM 构建错误反馈消息 — 迁移自 error_recovery.build_error_feedback"""
    if error_type == ErrorType.INVALID_ARGS:
        return f"工具 {tool_name} 执行失败（参数错误）: {error}\n请检查参数格式后重试，或换一种方法。"
    if error_type == ErrorType.FORBIDDEN:
        return f"工具 {tool_name} 被安全策略拦截: {error}\n请使用其他方法完成任务。"
    if error_type == ErrorType.TRANSIENT:
        return f"工具 {tool_name} 暂时不可用: {error}\n可以考虑稍后重试或使用替代方案。"
    return f"工具 {tool_name} 发生致命错误: {error}"


# 连续参数错误熔断阈值：模型反复按同一错误口径改参数只会烧 token，
# 到第 N 次直接禁工具收尾（沿已有的 forced_convergence 通道，不新增终态）。
_ARG_ERROR_CIRCUIT_THRESHOLD = 3


def note_tool_outcome(ctx, error_type: Optional[ErrorType]) -> None:
    """按工具结果更新连续参数错误计数；达到阈值时置熔断标志。

    这里只计数、只写 metadata，不往 messages 插话——driver 在下一轮 LLM 调用前
    统一注入收敛提示，避免打断 tool_calls 与 tool 结果的配对（vLLM 400 红线）。
    """
    meta = ctx.metadata
    if error_type == ErrorType.INVALID_ARGS:
        count = int(meta.get("consecutive_invalid_args", 0)) + 1
        meta["consecutive_invalid_args"] = count
        if count >= _ARG_ERROR_CIRCUIT_THRESHOLD and not meta.get("arg_error_circuit_tripped"):
            meta["arg_error_circuit_tripped"] = True
            logger.warning(
                "连续 %d 次工具参数错误，熔断工具调用 (run=%s)", count, ctx.run_id)
    else:
        meta["consecutive_invalid_args"] = 0


def build_tool_result_text(result, tool_name: str, ctx) -> str:
    """ToolResult → 给 LLM 的 tool 消息正文；同时维护连续参数错误计数。

    原逻辑内联在 driver 的串行/并行两段，改用单一入口避免两处分类口径漂移，
    也让 driver 这个超限文件不再增行。P1 观测校验挂在同一入口（见
    observation_check）：远端已执行的失败与参数错分流，并给出有界局部修正提示。
    """
    from .observation_check import (
        _active_args,
        build_local_correction_hint,
        build_remote_observation_feedback,
        is_remote_execution_failure,
        note_observation_success,
        note_tool_call_pattern,
    )

    if result.success:
        note_tool_outcome(ctx, None)
        note_observation_success(tool_name, ctx)
        hint = note_tool_call_pattern(tool_name, _active_args(ctx), True, ctx)
        return f"{result.output}\n{hint}" if hint else result.output
    if is_remote_execution_failure(result):
        # 远端命令已执行（退出码哨兵）不是参数格式错误：不计入参数错熔断，
        # 反馈按退出码/stderr 说明真实失败原因，并走观测校验的修正预算
        note_tool_outcome(ctx, None)
        text = build_remote_observation_feedback(tool_name, result, ctx)
    else:
        error_type = ErrorClassifier.classify_tool_error(
            result.error or "", tool_name, getattr(result, "error_kind", None))
        note_tool_outcome(ctx, error_type)
        text = build_error_feedback(result.error or "", tool_name, error_type)
        hint = build_local_correction_hint(tool_name, error_type, ctx)
        if hint:
            text += f"\n{hint}"
    # 失败时带回的 output（远程 stderr / 已产生的部分输出）一并回传，
    # 否则 Agent 只看得到一行 error，只能原样重试
    if result.output:
        text += f"\n--- 失败时的部分输出（末尾 2000 字）---\n{result.output[-2000:]}"
    pattern_hint = note_tool_call_pattern(tool_name, _active_args(ctx), False, ctx)
    if pattern_hint:
        text += f"\n{pattern_hint}"
    return text


async def retry_with_backoff(
    func: Callable[[], Awaitable[Any]],
    classifier: Optional[ErrorClassifier] = None,
    max_retries: int = 3,
    base_delay: float = 1.0,
    deadline_mono: Optional[float] = None,
) -> tuple[Any, Optional[str]]:
    """工具执行的指数退避重试 — 模块级函数（H13 修复 C3）

    让 Saddle 能直接调用，无需实例化 Stirrups。重试决策读 ToolResult 上执行边界
    写好的 error_kind/retryable；未标注时回退关键字分类。每次尝试与退避前都检查
    任务级 deadline（Saddle 用 run_started_mono + max_wall_clock_s 传入）。

    Args:
        func: 待重试的异步函数
        classifier: 错误分类器（None 时新建）
        max_retries: 最大重试次数
        base_delay: 基础延迟（指数退避）
        deadline_mono: 任务级 monotonic 截止时刻；None 表示不校验预算

    Returns:
        (result, error) — result 不为 None 表示成功
    """
    clf = classifier or ErrorClassifier()
    last_error: Optional[str] = None
    last_result: Any = None
    for attempt in range(max_retries):
        if deadline_mono is not None and time.monotonic() >= deadline_mono:
            return last_result, last_error or "任务级 deadline 已到，放弃重试"
        try:
            result = await func()
        except Exception as e:
            result = None
            last_error = str(e)
        else:
            # ToolRegistry.execute 把工具内异常统一转成 ToolResult(success=False)，
            # 只盯着抛出的异常等于「瞬时错误重试」这条 H13 C3 路径永不触发。
            # 失败结果同样送进分类器，仅可重试的瞬时错误才退避。
            if getattr(result, "success", True) is not False:
                return result, None
            last_error = str(getattr(result, "error", "") or "") or "工具执行失败"
            last_result = result
        kind = clf.classify_tool_error(
            last_error or "", "", getattr(result, "error_kind", None),
        )
        explicit = getattr(result, "retryable", None) if result is not None else None
        can_retry = explicit if explicit is not None else (kind == ErrorType.TRANSIENT)
        if not can_retry:
            # 不可重试（参数错/权限拦截/致命/工具显式声明）立即返回首次失败结果
            return last_result, last_error
        if attempt < max_retries - 1:
            delay = base_delay * (2 ** attempt)
            if deadline_mono is not None and time.monotonic() + delay >= deadline_mono:
                return last_result, last_error or "重试预算不足，放弃重试"
            await asyncio.sleep(delay)
    return last_result, last_error


@dataclass
class Stirrups:
    """
    马镫 — 错误恢复 + LLM 重试 + 回滚

    职责：
    1. call_llm: 带分类重试的 LLM 调用（上下文超限时触发压缩）
    2. undo: 按 LIFO 顺序回滚操作
    3. undo_all: 回滚整个 run 的所有操作

    工具级指数退避重试见模块级 retry_with_backoff（Saddle 直接调用，无需实例化）。
    """

    llm_client: Any  # LLMClient 协议实现
    classifier: ErrorClassifier = field(default_factory=ErrorClassifier)
    # 视觉多模态内容块（image_url，由 Harness.assemble 注入，
    # per-run）。None/空 = 本 run 无图片，LLM 请求零变化。
    images: Optional[list] = None
    # 上下文压缩回调（由 Bridle 注入）
    _compress_callback: Optional[Callable[[RunContext, bool], Awaitable[None]]] = None
    # 消息重建回调（由 Harness 注入）：压缩后按 ctx 重新组装消息列表。
    # 审查修复：压缩回调只更新 ctx（messages/摘要元数据），而 call_llm 的
    # messages 入参是压缩前快照 — 不重建则重试请求体不缩水，必然再次 400
    # P1 起 Bridle.assemble 为 async（生成式摘要需 await），注解同步改为 Awaitable
    _messages_rebuilder: Optional[Callable[[RunContext], Awaitable[list[dict[str, str]]]]] = None
    # 备用模型切换回调（由 Harness 注入，per-run）：TRANSIENT 重试耗尽后调用；
    # None=本 run 未配置备用，行为与引入前完全一致。
    _fallback_switch: Optional[Callable[[RunContext], Awaitable[None]]] = None

    def set_fallback_switch(
        self,
        cb: Optional[Callable[[RunContext], Awaitable[None]]],
    ) -> None:
        """Harness 注入备用模型切换回调（每 run 重置，防上一 run 闭包泄漏）"""
        self._fallback_switch = cb

    def set_compress_callback(
        self,
        cb: Callable[[RunContext, bool], Awaitable[None]],
    ) -> None:
        """Bridle 注入上下文压缩回调"""
        self._compress_callback = cb

    def set_messages_rebuilder(
        self,
        cb: Callable[[RunContext], Awaitable[list[dict[str, str]]]],
    ) -> None:
        """Harness 注入消息重建回调（压缩后重取；Bridle.assemble 为 async）"""
        self._messages_rebuilder = cb

    # 备用切换的 per-run 标记键（ctx.metadata）：True=本 run 已尝试过切换
    _FALLBACK_ATTEMPTED_KEY = "model_fallback_attempted"

    async def call_llm(
        self,
        ctx: RunContext,
        messages: list[dict[str, str]],
        tools: list[dict[str, Any]],
    ) -> LLMOutput:
        """带分类重试与备用回退的 LLM 调用（M9-3）

        - TRANSIENT: 指数退避重试；耗尽后若配置了备用模型则切换重试一轮（每 run 一次）
        - INVALID_ARGS (上下文超限): 触发压缩后重试（切端点解决不了，不触发回退）
        - FATAL: 直接抛出（认证/配置错误换端点无用，不触发回退）
        """
        from agent_trace.runtime import llm_span

        try:
            with llm_span(ctx, messages, tools) as sp:
                out = await self._call_llm_with_retries(
                    ctx, messages, tools,
                    on_messages_rebuilt=lambda m: sp.replace_input_messages(m, True),
                )
                sp.complete(out)
                return out
        except Exception as e:
            cb = self._fallback_switch
            if cb is None:
                raise
            if self.classifier.classify_llm_error(str(e)) != ErrorType.TRANSIENT:
                raise
            # 每 run 只切一次：备用也半死时反复横跳只会拖长失败时间
            if ctx.metadata.get(self._FALLBACK_ATTEMPTED_KEY):
                raise
            ctx.metadata[self._FALLBACK_ATTEMPTED_KEY] = True
            try:
                await cb(ctx)
            except Exception as switch_err:
                # 备用不可用（配置不全/密钥解密失败）：如实留痕并抛**原始**错误，
                # 绝不把「切备用失败」伪装成别的失败原因。裸 raise 在嵌套 except
                # 里会重抛 switch_err 而不是 e —— 必须显式 raise e。
                logger.warning("备用模型切换失败，放弃回退: %s", switch_err)
                raise e
            with llm_span(ctx, messages, tools) as sp_fb:
                out_fb = await self._call_llm_with_retries(
                    ctx, messages, tools,
                    on_messages_rebuilt=lambda m: sp_fb.replace_input_messages(m, True),
                )
                sp_fb.complete(out_fb)
                return out_fb

    async def _call_llm_with_retries(
        self,
        ctx: RunContext,
        messages: list[dict[str, str]],
        tools: list[dict[str, Any]],
        on_messages_rebuilt: Optional[Callable[[list[dict[str, str]]], None]] = None,
    ) -> LLMOutput:
        """
        带分类重试的 LLM 调用（单端点内）

        思考预算：从 ctx.config.max_reasoning_tokens 读取（由意图识别器在 run 启动时
        写入），Driver 可在每轮调用前动态更新该字段实现"首轮宽、后续严"的策略。
        """
        max_retries = ctx.config.llm_max_retries
        last_error: Optional[Exception] = None
        # 审查 NIT：call_llm 内强制压缩次数守卫。原实现对每次 INVALID_ARGS（上下文超限）
        # 失败都触发一次 force 压缩 — 压缩无法进一步收缩时（摘要已最小）会反复执行
        # 昂贵的压缩 LLM 调用，直到重试耗尽；同一 call 内最多压一次，之后直接失败。
        compress_attempts = 0
        _MAX_COMPRESS_PER_CALL = 1

        # 思考预算（仅 enable_thinking=True 时有意义）
        # None 表示不限制；int 透传给 vLLM chat_template_kwargs.thinking_budget
        reasoning_budget = ctx.config.max_reasoning_tokens
        if not ctx.config.enable_thinking:
            # 思考未开启时显式传 None，避免无意义参数
            reasoning_budget = None

        for attempt in range(max_retries + 1):
            try:
                # 有图才传 images：无图连 kwarg 都不出 —— 测试替身与备用客户端
                # 的 call() 不必感知这个参数（协议向后兼容）
                image_kw = {"images": self.images} if self.images else {}
                return await self.llm_client.call(
                    messages=messages,
                    tools=tools,
                    model=ctx.llm_model,
                    temperature=ctx.config.temperature,
                    top_p=ctx.config.top_p,
                    max_tokens=ctx.config.max_tokens,
                    enable_thinking=ctx.config.enable_thinking,
                    reasoning_max_tokens=reasoning_budget,
                    **image_kw,
                )
            except Exception as e:
                last_error = e
                err_str = str(e)
                kind = self.classifier.classify_llm_error(err_str)

                logger.warning(
                    "LLM 调用失败 [%s] attempt=%d/%d: %s",
                    kind.value, attempt + 1, max_retries + 1, err_str,
                )

                if kind == ErrorType.FATAL:
                    raise

                if kind == ErrorType.INVALID_ARGS and self._compress_callback:
                    if compress_attempts < _MAX_COMPRESS_PER_CALL:
                        # 上下文超限 → 强制压缩后重试
                        compress_attempts += 1
                        logger.info("触发上下文压缩后重试 (第 %d 次)", compress_attempts)
                        await self._compress_callback(ctx, force=True)
                        # 审查修复：压缩只改写 ctx，messages 入参仍是旧快照 →
                        # 必须重建，否则重试请求体未变小必然再次 400，且
                        # compress_attempts 耗尽后误报"压缩后仍超限"
                        if self._messages_rebuilder is not None:
                            messages = await self._messages_rebuilder(ctx)
                            if on_messages_rebuilt is not None:
                                on_messages_rebuilt(messages)
                        continue
                    # 压缩后仍超限 — 再压一次也是同样结果，直接失败
                    logger.error("上下文压缩后仍超限，放弃重试: %s", err_str)
                    raise

                if kind == ErrorType.TRANSIENT and attempt < max_retries:
                    delay = 2.0 ** attempt  # 1s, 2s, 4s
                    await asyncio.sleep(delay)
                    continue

                # 重试耗尽
                raise

        # 不应到达
        raise last_error or RuntimeError("LLM 调用失败（未知原因）")

    async def undo(self, actions: list[UndoAction]) -> None:
        """按 LIFO 顺序回滚指定操作"""
        for action in reversed(actions):
            try:
                await action.apply_reverse()
            except Exception as e:
                logger.warning("回滚失败 %s: %s", type(action).__name__, e)

    async def undo_all(self, ctx: RunContext) -> None:
        """回滚整个 run 的所有操作"""
        await self.undo(ctx.undo_stack)
        ctx.undo_stack.clear()
