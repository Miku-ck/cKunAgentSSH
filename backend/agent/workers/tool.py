"""fanout_recon 工具：把多个独立只读侦察子任务并发扇出给 WorkerPool 并汇总精炼结论。

只读安全证明（与 plan_mode 共用）：
1. 外层工具本身不执行任何命令；只构造 kind='recon' 的 WorkerTask；
2. WorkerTask.allowed_tools 恒为 READONLY_TOOLS（10 个观测工具），且 run_governed_loop
   对 kind='recon' 强制校验 allowed_tools ⊆ READONLY_TOOLS（越界直接拒绝启动）；
3. Worker 内部 sub_ctx 继承主 run 的 permission_mode，内层每次调用仍过主 run 的同一套
   Reins（含 PlanModeGuard 路径/命令内容级判定）与 Saddle。
"""
from __future__ import annotations

import asyncio
import logging

from agent.harness.contracts import READONLY_TOOLS
from agent.tools import BaseTool, ToolContext, ToolMeta, ToolResult
from agent.workers.contracts import WorkerTask
from agent.workers.governed_loop import resolve_subagent_model_config
from agent.workers.pool import WorkerPool

logger = logging.getLogger(__name__)

MAX_FANOUT_TASKS = 8
DEFAULT_FANOUT_CONCURRENCY = 3
FANOUT_TASK_TIMEOUT_S = 180.0
# 单次扇出共享 token 预算（T2）：按子任务数线性给额、总额封顶。此前 token_cap=0
# 等于不限，最坏 8 任务 × 6 轮无上限烧 token；触顶后 WorkerPool 停止派发新任务，
# 正在跑的 Worker 在 budget_guard 返回 False 后基于现有观测收尾。
FANOUT_TOKEN_CAP_PER_TASK = 24000
FANOUT_TOKEN_CAP_MAX = 120000
DEFAULT_FANOUT_SYSTEM = "你是受限只读侦察专家，只使用只读观测工具取证，并返回精炼、可核验的中文结论。"


class FanoutReconTool(BaseTool):
    name = "fanout_recon"
    description = (
        "并发扇出多个相互独立的只读侦察子任务（1~8 个，最多 3 路并发），每个子任务在隔离"
        "上下文中执行只读观测工具后只回传精炼结论与状态。适合：同时检查多个维度（磁盘/内存/"
        "网络/日志/进程）或多个独立检查面。子任务仅有只读能力，写操作请主 Agent 串行执行。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_FANOUT_TASKS,
                "items": {
                    "type": "object",
                    "properties": {
                        "goal": {
                            "type": "string",
                            "description": "子任务要查清的具体问题（需独立可执行）",
                        },
                        "target_host": {
                            "type": "string",
                            "description": "目标主机标签（可选；配合 ssh_session_id 用于按机并行隔离）",
                        },
                        "ssh_session_id": {
                            "type": "string",
                            "description": "可选：该子任务绑定的已建立 SSH 会话 ID；不传则沿用当前会话",
                        },
                        "system_prompt": {
                            "type": "string",
                            "description": "可选角色补充，如“专注网络链路排查”",
                        },
                        "extra_context": {
                            "type": "string",
                            "description": "可选已知线索/报错片段",
                        },
                    },
                    "required": ["goal"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["tasks"],
        "additionalProperties": False,
    }
    meta = ToolMeta(
        risk_level="safe",
        reversible=True,
        cacheable=False,
        timeout=300.0,
    )

    async def execute(self, context: ToolContext, tasks: list[dict]) -> ToolResult:
        governance = getattr(context, "governance", None)
        reins = getattr(governance, "reins", None) if governance is not None else None
        saddle = getattr(governance, "saddle", None) if governance is not None else None
        if reins is None or saddle is None:
            return ToolResult(
                False, "", "fanout_recon 治理通道未注入（governance 缺失），拒绝启动。",
                priority="high",
            )
        if not isinstance(tasks, list) or not tasks:
            return ToolResult(False, "", "tasks 不能为空数组", priority="high")
        if len(tasks) > MAX_FANOUT_TASKS:
            return ToolResult(
                False, "", f"单次最多扇出 {MAX_FANOUT_TASKS} 个子任务，收到 {len(tasks)} 个；请分批调用",
                priority="high",
            )

        specs: list[WorkerTask] = []
        for i, item in enumerate(tasks, start=1):
            if not isinstance(item, dict):
                return ToolResult(False, "", f"第 {i} 个子任务不是对象", priority="high")
            goal = str(item.get("goal") or "").strip()[:2000]
            if not goal:
                return ToolResult(False, "", f"第 {i} 个子任务的 goal 不能为空", priority="high")
            sys_prompt = str(item.get("system_prompt") or "").strip() or DEFAULT_FANOUT_SYSTEM
            specs.append(WorkerTask(
                goal=goal, system_prompt=sys_prompt,
                extra_context=str(item.get("extra_context") or "").strip()[:4000],
                kind="recon", target_host=str(item.get("target_host") or "").strip()[:200],
                ssh_session_id=str(item.get("ssh_session_id") or "").strip()[:200],
                allowed_tools=tuple(sorted(READONLY_TOOLS)),
                timeout_s=FANOUT_TASK_TIMEOUT_S, max_iterations=6,
            ))

        try:
            model_cfg = await asyncio.to_thread(resolve_subagent_model_config)
        except Exception as e:
            logger.warning("fanout_recon 获取模型配置失败: %s", e)
            return ToolResult(False, "", f"fanout_recon 读取模型配置失败: {e}", priority="high")
        if not model_cfg:
            return ToolResult(False, "", "fanout_recon 未找到可用模型配置", priority="high")

        token_cap = min(len(specs) * FANOUT_TOKEN_CAP_PER_TASK, FANOUT_TOKEN_CAP_MAX)
        pool = WorkerPool(max_concurrency=DEFAULT_FANOUT_CONCURRENCY, token_cap=token_cap)
        artifacts = await pool.run_batch(
            specs, tool_ctx=context, reins=reins, saddle=saddle, model_cfg=model_cfg)

        blocks = [art.render_block(i) for i, art in enumerate(artifacts, start=1)]
        combined = "\n\n".join(blocks)
        ok_count = sum(1 for a in artifacts if a.status == "completed")
        if ok_count == 0:
            return ToolResult(
                False, combined, f"{len(artifacts)} 个侦察子任务全部未正常完成", priority="high")
        header = f"[fanout_recon 汇总] 共 {len(artifacts)} 个子任务，正常完成 {ok_count} 个（顺序与输入一致）。\n\n"
        return ToolResult(True, header + combined, priority="normal")
