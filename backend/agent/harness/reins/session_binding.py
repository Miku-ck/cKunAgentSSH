"""会话绑定同步拦截器 — 把 ssh_connect 建立的新会话写回 RunContext。

为什么放在 POST_TOOL_CALL 且只改 ctx 不发 inject_messages：
driver 在 POST_TOOL_CALL 之后、tool 结果消息之前 extend(ctx.messages)，此时注入
role=user 消息会插在 assistant(tool_calls) 与 tool 结果之间（严格供应商会 400）。
连接详情与目标机画像已经由 ssh_connect 的 tool 结果文本回灌给模型，无需重复注入。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..contracts import ReinDecision, ReinPoint, RunContext

logger = logging.getLogger(__name__)


@dataclass
class SessionBindingRein:
    point: ReinPoint = field(default=ReinPoint.POST_TOOL_CALL, init=False)
    priority: int = field(default=25, init=False)

    async def check(self, ctx: RunContext) -> ReinDecision:
        # 并行工具段里别的工具 POST 先触发时不得消费 ssh_connect 刚写入的 pending_session
        active = getattr(ctx, "active_tool_call", None)
        if isinstance(active, dict) and active.get("tool") and active.get("tool") != "ssh_connect":
            return ReinDecision()
        binding = (getattr(ctx, "metadata", None) or {}).get("env_binding")
        pend = binding.pop("pending_session", None) if isinstance(binding, dict) else None
        if not isinstance(pend, dict) or not pend.get("session_id"):
            return ReinDecision()
        sid = str(pend["session_id"])
        ctx.ssh_session_id = sid
        env = str(pend.get("environment") or "") or getattr(ctx, "environment", "test")
        ctx.environment = env
        ctx.metadata["target_host"] = str(pend.get("host") or ctx.metadata.get("target_host") or "")
        ctx.metadata["environment_source"] = "connection"
        ctx.metadata["ssh_target_label"] = str(pend.get("name") or "")
        logger.info(
            "运行会话已切换到新建 SSH 会话 run=%s sid=%s host=%s env=%s",
            ctx.run_id, sid[:12], ctx.metadata.get("target_host", ""), env,
        )
        return ReinDecision()
