"""进程内多 Worker 契约（Task -> Artifact，借鉴 A2A 语义但不走网络协议）。

通信边界说明：同进程主/子 Worker 共享治理句柄（Reins/Saddle），直接传递 Python
对象与协程结果；只有跨进程外部 Agent 才由适配器翻译为 A2A 协议。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4

from agent.harness.contracts import READONLY_TOOLS

# kind 取值：
#   recon  —— 只读侦察（默认，工具白名单 READONLY_TOOLS）
#   write  —— 受限执行（必须由调用方显式给 allowed_tools，池按 target_host 串行）
#   verify —— 证据复核（只读/验证工具子集）
WORKER_KINDS = ("recon", "write", "verify")

# status 取值：
#   completed / failed / timeout / canceled / budget_exceeded
@dataclass
class WorkerTask:
    goal: str
    task_id: str = field(default_factory=lambda: uuid4().hex)
    system_prompt: str = ""
    extra_context: str = ""
    kind: str = "recon"
    target_host: str = ""
    ssh_session_id: str = ""  # 可选独立 SSH 会话；为空时沿用主 run 的会话
    allowed_tools: tuple[str, ...] = tuple(sorted(READONLY_TOOLS))
    timeout_s: float = 180.0
    budget_tokens: int = 0  # 0 = 不单独限制本 Worker token（仍受池级共享预算约束）
    max_iterations: int = 6


@dataclass
class WorkerArtifact:
    task_id: str
    goal: str = ""
    target_host: str = ""
    status: str = "completed"
    summary: str = ""
    evidence: list[str] = field(default_factory=list)
    unverified_items: list[str] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str = ""

    @property
    def total_tokens(self) -> int:
        return int(self.prompt_tokens) + int(self.completion_tokens)

    def render_block(self, index: int) -> str:
        """渲染给主模型阅读的紧凑结论块（不含原始工具全量输出）。"""
        lines = [f"### 子任务 {index}（{self.status}）", f"目标：{self.goal}"]
        if self.target_host:
            lines.append(f"目标主机标签：{self.target_host}")
        if self.summary:
            lines.append(self.summary)
        if self.error:
            lines.append(f"失败原因：{self.error}")
        if self.unverified_items:
            lines.append("未验证项：" + "；".join(self.unverified_items[:4]))
        lines.append(f"消耗 tokens：{self.total_tokens}")
        return "\n".join(lines)
