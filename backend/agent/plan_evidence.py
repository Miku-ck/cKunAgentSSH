"""步骤完成证据观测校验（M1-2）— 让 step_transition 的 completed 不只靠文本非空。

为什么需要这一层：
- goal_plan_fsm.can_transition 只校验 evidence 非空（刻意不解析文案写法）；
- 但远程命令工具常把非零退出码放在 output 尾部哨兵 `[exit_code=N]` 里返回，
  模型可能把一次失败命令的回显当「完成证据」写进 evidence；
- 本模块只看「真实观测记录」（由 Saddle 写入 ToolContext.run_observations 共享列表），
  不做文案匹配，也不动 FSM 矩阵：
    1. 只统计非记账类工具（排除 goal_propose / plan_propose / step_transition / todo_write）；
    2. 至少要有 1 次工具级成功返回的观测，否则拒绝 completed；
    3. 含 `[exit_code=N]` 哨兵的观测中，最近至多 3 次退出码全为非零则拒绝
       （中间失败过、但最近一次已恢复 rc=0 的放行）；
    4. 无哨兵的工具（文件读取/知识库/API 等）只要有工具级成功返回即视为有效观测，不误杀。

兼容约定：run_observations 为 None（老单测/直连工具未注入观测列表）时原样放行。
"""
from __future__ import annotations

from typing import Any

from agent.remote_protocol import has_exit_sentinel, remote_parts

# 记账/元工具：只改流程状态或加载说明，不构成「步骤已在目标环境达成」的观测
BOOKKEEPING_TOOLS = frozenset({
    "step_transition", "goal_propose", "plan_propose", "todo_write", "load_skill",
})

_MAX_OBSERVATIONS = 12
_OBS_TAIL_CHARS = 4000


def record_tool_observation(
    obs_list: list[dict[str, Any]] | None,
    tool_name: str,
    success: bool,
    output: str,
    error: str = "",
    pending_delivery: bool = False,
) -> None:
    """原地追加一条工具观测到共享列表（Saddle 每次执行后调用）。

    pending_delivery（可见终端尚未真正执行）不记入：未落地的交付不能当完成证据。
    原地切片裁剪而非重新赋值 list：ToolContext 持有的是 ctx.metadata 里的同一引用。
    """
    if obs_list is None or pending_delivery or tool_name in BOOKKEEPING_TOOLS:
        return
    text = output if (output or "").strip() else (error or "")
    obs_list.append({
        "tool": str(tool_name or ""),
        "success": bool(success),
        "output": text[-_OBS_TAIL_CHARS:],
    })
    excess = len(obs_list) - _MAX_OBSERVATIONS
    if excess > 0:
        del obs_list[:excess]


def _exit_code_of(obs: dict[str, Any]) -> int | None:
    text = str(obs.get("output") or "")
    if not has_exit_sentinel(text):
        return None
    return remote_parts(text)[2]


def validate_step_evidence(
    to_status: str,
    evidence: str,
    observations: list[dict[str, Any]] | None,
) -> tuple[bool, str]:
    """返回 (是否放行, 拒绝原因)。只拦 completed 的观测缺失/复测失败场景。"""
    if observations is None or to_status != "completed":
        return True, ""
    if not observations:
        return False, (
            "尚无有效工具观测记录：标记 completed 前请先执行至少一次验证/读取工具，"
            "并将关键输出写入 evidence。"
        )
    successful = [o for o in observations if o.get("success")]
    if not successful:
        return False, (
            "近期工具观测均为失败返回，不能作为完成证据；请先排查错误拿到成功结果后再推进。"
        )
    rcs = [rc for o in successful if (rc := _exit_code_of(o)) is not None]
    if not rcs:
        # 非哨兵类工具（文件/知识库/接口）：有工具级成功返回即放行，避免误伤非 SSH 步骤
        return True, ""

    # 取最近 3 次带退出码的成功执行观测：允许「中间失败过、最后一次已验证 rc=0」，
    # 但拦住「早期绿过一次、最近复测连续非零」的假完成。
    recent_rcs = rcs[-3:]
    if all(rc != 0 for rc in recent_rcs):
        return False, (
            f"最近 {len(recent_rcs)} 次远程命令退出码均非零（{recent_rcs}），不能作为完成证据；"
            "请先修复问题并用退出码为 0 的验证命令确认后再标记 completed。"
        )
    return True, ""
