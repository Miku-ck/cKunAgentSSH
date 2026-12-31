"""
侦察子 Agent — 让主 Agent 把「取证型子任务」交给一个受限子 Agent 处理

本模块为兼容薄壳：受限 ReAct 治理循环内核已抽到 `agent/workers/governed_loop.py`
（供 spawn_subagent 与 WorkerPool / fanout_recon 共用同一实现，避免两份循环漂移）。

安全契约（由内核强制执行）：
- 子 Agent 在**自己的上下文**里执行只读观测工具（contracts.READONLY_TOOLS），
  现场取证后只把【结论】回传主 Agent —— 观测原文不进主 Agent 上下文；
- 治理强制性：每次工具调用过主 run 的同一套 Reins（PRE/POST）与 Saddle 沙箱；
  治理通道缺失时**拒绝启动**，绝不降级成免审后门；
- 工具面双重封死：schema 白名单过滤 + 本地执行前复查；
- 无独立审批通道：需要审批被拦截的调用按拦截处理，子模型自行换路；
- 失败诚实上报：模型配置取不到 / LLM 失败 / 空正文 / 墙钟超时一律以异常上抛，
  由 execute 包成 ToolResult(False)，绝不把失败说明包装成「分析结果」；
- token 计入主 Agent CostTracker，且总墙钟预算 _SUBAGENT_TOTAL_BUDGET 现已由
  内核外层 asyncio.wait_for 强制消费（不再只是 meta.timeout 声明值）。

保留的兼容接口（既有单测直接调用/monkeypatch）：
- `SpawnSubagentTool.execute(context, task, system_prompt, extra_context)`
- `SpawnSubagentTool._run_subagent(task, system_prompt, extra_context, tool_ctx, reins, saddle)`
- `SpawnSubagentTool._get_model_config()`
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from agent.tools import BaseTool, ToolResult, ToolMeta, ToolContext
from agent.workers.governed_loop import (
    DEFAULT_LLM_TIMEOUT as _SUBAGENT_LLM_TIMEOUT,
    DEFAULT_MAX_ITERATIONS as _MAX_SUBAGENT_ITERATIONS,
    DEFAULT_TOTAL_BUDGET as _SUBAGENT_TOTAL_BUDGET,
    MAX_RESULT_CHARS as _MAX_RESULT_CHARS,
    MAX_WORKER_TOKENS_PER_TURN as _MAX_SUBAGENT_TOKENS,
    record_tokens as _record_tokens_impl,
    resolve_subagent_model_config,
    run_governed_loop,
    worker_system_prompt,
)

logger = logging.getLogger(__name__)

__all__ = [
    "SpawnSubagentTool",
    "_MAX_SUBAGENT_TOKENS",
    "_MAX_SUBAGENT_ITERATIONS",
    "_SUBAGENT_LLM_TIMEOUT",
    "_SUBAGENT_TOTAL_BUDGET",
    "_MAX_RESULT_CHARS",
]


class SpawnSubagentTool(BaseTool):
    """侦察子 Agent 工具（受限只读 Worker 的单任务薄封装）"""

    name = "spawn_subagent"
    description = (
        "启动一个侦察子 Agent 处理取证型子任务。子 Agent 在自己的上下文里执行"
        "只读观测工具（系统概览/进程检查/端口探测/日志读取/文件读取/检索等），"
        "多轮取证后只返回结论文本，原始观测输出不会占用主对话上下文。"
        "适合：多工具观测扇出、日志/文件排查、需要大段原始输出分析的任务。"
        "子 Agent 只有只读能力，不能写文件/执行命令/管理服务。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": "子任务描述，需清晰独立，包含足够上下文让子 Agent 理解要查什么、回什么结论",
            },
            "system_prompt": {
                "type": "string",
                "description": "子 Agent 的角色设定/专长指引。例如：'你是一位 Linux 运维专家，专注于性能瓶颈定位'",
            },
            "extra_context": {
                "type": "string",
                "description": "可选的额外上下文（如报错信息、已知线索等），会拼接到 task 之后",
            },
        },
        "required": ["task", "system_prompt"],
        "additionalProperties": False,
    }
    meta = ToolMeta(
        risk_level="safe",
        reversible=True,
        cacheable=False,
        # 整体墙钟预算上限（秒）：由 governed_loop 外层 asyncio.wait_for 强制消费
        timeout=_SUBAGENT_TOTAL_BUDGET,
    )

    async def execute(self, context: ToolContext, task: str,
                      system_prompt: str, extra_context: str = "") -> ToolResult:
        if not (task or "").strip():
            return ToolResult(False, "", "task 不能为空", priority="high")
        if not (system_prompt or "").strip():
            return ToolResult(False, "", "system_prompt 不能为空", priority="high")
        governance = getattr(context, "governance", None)
        reins = getattr(governance, "reins", None) if governance is not None else None
        saddle = getattr(governance, "saddle", None) if governance is not None else None
        if reins is None or saddle is None:
            logger.error("spawn_subagent 缺少治理通道（governance 未注入），拒绝启动")
            return ToolResult(
                False, "",
                "子 Agent 治理通道未注入（governance 缺失），拒绝启动。"
                "请通过 Agent 运行入口（harness.run）使用本工具。",
                priority="high",
            )

        try:
            result_text = await self._run_subagent(
                task=task,
                system_prompt=system_prompt,
                extra_context=extra_context or "",
                tool_ctx=context,
                reins=reins,
                saddle=saddle,
            )
            return ToolResult(True, result_text, priority="normal")
        except Exception as e:
            logger.exception("子 Agent 运行失败")
            return ToolResult(False, "", f"子 Agent 运行失败: {e}", priority="high")

    async def _run_subagent(
        self,
        task: str,
        system_prompt: str,
        extra_context: str,
        tool_ctx: ToolContext,
        reins,
        saddle,
    ) -> str:
        """调用共享治理循环内核；非 completed 一律转 RuntimeError 保持失败上抛契约。"""
        from agent.harness.contracts import READONLY_TOOLS

        model_cfg = await asyncio.to_thread(self._get_model_config)
        if not model_cfg:
            raise RuntimeError("[子 Agent] 未找到可用模型配置，无法运行")
        art = await run_governed_loop(
            goal=task,
            system_prompt=system_prompt,
            extra_context=extra_context or "",
            allowed_tools=tuple(sorted(READONLY_TOOLS)),
            tool_ctx=tool_ctx,
            reins=reins,
            saddle=saddle,
            model_cfg=model_cfg,
            max_iterations=_MAX_SUBAGENT_ITERATIONS,
            timeout_s=_SUBAGENT_TOTAL_BUDGET,
            llm_timeout=_SUBAGENT_LLM_TIMEOUT,
            max_tokens_per_turn=_MAX_SUBAGENT_TOKENS,
            task_id="spawn_subagent",
            kind="recon",
        )
        if art.status == "completed" and art.summary:
            return art.summary
        raise RuntimeError(art.error or "[子 Agent 返回空内容]")

    @staticmethod
    def _subagent_system_prompt(base_prompt: str, has_tools: bool) -> str:
        return worker_system_prompt(base_prompt, has_tools, kind="recon")

    @staticmethod
    def _record_tokens(tool_ctx: ToolContext, llm_out) -> None:
        _record_tokens_impl(tool_ctx, llm_out)

    def _get_model_config(self) -> Optional[dict]:
        return resolve_subagent_model_config()
