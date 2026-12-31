"""主引擎策略分叉控制器 — 把 route_decision 从标签升级为执行拓扑开关。

三种策略在主循环上的真实拓扑差异：
- react_direct：零干预直通现有 ReAct（不改权限、不裁工具、不注入策略块、不截停）。
- plan_replan：Plan-Execute-Replan 闭环。
  · 规划期强制 ctx.metadata["permission_mode"] = "plan"（PlanModeGuard 硬拦截写操作，
    即使工具已弹「始终允许」也不放行），工具 schema 同步裁到只读面；
  · 本会话新建 awaiting_approval 计划后立即停循环（跳过 CompletionGuard「把计划当结果
    交付算未完成」的误判），输出明确待批准说明并推送 goal/plan 快照刷新信号；
  · 会话原本已有 awaiting_approval 计划（用户追问风险/细节）时不抢答截停，只读答疑即可；
  · 计划经用户 REST 批准后（approved_by='user' 的 approved/active）切到执行期：恢复原
    权限模式（normal/auto，绝不自动放宽成 auto）、恢复完整工具表、按步骤纪律推进；
    未竟步骤交由 GoalContinuationEngine 跨 run 推进与 M1-3 受阻自动重规划。
- parallel_fanout：主引擎循环前确定性发起一次 fanout_recon（合成一次真实工具调用走
  Driver 原 ACT 管线，完整经过 Reins/Saddle/审计/消息配对），汇总 Worker 产物后再进入
  主 ReAct 循环做综合与按需补查；工具不可用时显式记录回退原因并走原 ReAct。

边界：
- 无 ctx.metadata["route_decision"] 的 run（enable_intention_guide=False 的 headless/定时
  任务与旧测试）self.active=False，所有钩子严格透传，零行为差异；
- 计划批准权只在用户：本模块只读 status / approved_by 做拓扑判断，绝不调用任何批准或
  目标达成裁决入口。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from agent.intent_router import ExecutionStrategy
from agent.workers.tool import MAX_FANOUT_TASKS

from .contracts import RunContext, ToolCall, TraceEvent
from .reins.core import _COMMAND_EXEC_TOOLS
from .reins.goal_plan import build_snapshot_event, ensure_goal_plan_reins
from .reins.plan_mode import PLAN_READ_ONLY_TOOLS

logger = logging.getLogger(__name__)

# 规划阶段纯文本（不交 plan_propose）允许的有界纠偏次数：超过后安全停机并如实告知
MAX_PLAN_TEXT_RETRIES = 2

_PHASE_PLANNING = "planning"
_PHASE_REVIEW = "planning_review"
_PHASE_EXECUTING = "executing"
_PHASE_AWAITING = "awaiting_approval"

# 只读规划期允许暴露给模型的工具面：静态只读白名单 + 命令执行入口（后者由
# classify_plan_action 做命令内容级白名单判定，PlanModeGuard 执行前硬拦截非只读命令）。
_PLAN_SCHEMA_TOOLS: frozenset[str] = frozenset(PLAN_READ_ONLY_TOOLS) | frozenset(
    _COMMAND_EXEC_TOOLS
)

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

_PLANNING_GUIDE = (
    "[策略引擎 · 只读规划阶段] 主引擎已把本任务强制分叉到 plan_replan 策略，权限模式已由系统"
    "锁定为 plan（PlanModeGuard 会硬拦截一切写操作，「始终允许」授权也不能绕过）。\n"
    "工作顺序：1) 先用只读观测/读取/只读命令核实必要现状（不要为凑步数重复调查）；"
    "2) 若会话尚无目标，先调用 goal_propose 写明目标与成功标准（若工具提示已存在目标则跳过）；"
    "3) 调用 plan_propose 提交 3~10 个有序、交付物明确的执行步骤。"
    "plan_propose 成功后本轮会自动停止并等待用户批准，批准前严禁尝试任何变更操作。"
)
_REVIEW_GUIDE = (
    "[策略引擎 · 待批准计划答疑] 本会话已有一份等待用户批准的计划，系统继续保持只读保护。"
    "请直接回答用户本轮问题（解释步骤、分析风险与影响面、说明执行前提等）；若用户要求改动"
    "计划步骤，请引导用户在计划卡片上点击「重规划/重置」后再提交新版本，不要在当前等待"
    "批准状态下反复调用 plan_propose，更不要尝试写操作。"
)
_EXECUTING_GUIDE = (
    "[策略引擎 · 批准计划执行阶段] 当前会话计划已由用户显式批准，只读强制已解除，按会话原"
    "审批/权限模式执行。请按顺序推进未完成步骤：开始前用 step_transition 置 in_progress，"
    "完成后附真实可核验证据再置 completed（命令类须有效退出码证据），受阻时如实转 blocked"
    "并写明原因，不要静默跳步。未竟步骤后续由持续执行引擎接管，目标是否达成最终由用户裁决。"
)
_RETRY_PROMPT = (
    "[计划策略纠偏] 当前处于系统强制的只读规划阶段，尚未收到可调用的结构化计划提案。"
    "纯文字描述计划不会进入批准门，也不能直接收尾。请立即行动：若会话尚无目标先调用 "
    "goal_propose；随后必须调用 plan_propose 工具提交有序步骤列表（steps）。若现状信息不足，"
    "先用只读工具补查关键事实再提交。"
)


@dataclass
class StrategyDirective:
    """一轮 LLM / 工具执行后策略控制器给 Driver 的循环控制指令。"""

    action: str = "continue"  # continue | stop | retry | complete
    reason: str = ""          # stop 时写入 route_stop_reason 与 state transition event
    prompt: str = ""          # retry 时追加到 ctx.messages 的 user 角色纠偏消息
    content_extra: str = ""   # stop 时已通过 content 事件发出的文本（供 full_content 对齐）
    events: list[TraceEvent] = field(default_factory=list)


def _schema_tool_name(schema: dict[str, Any]) -> str:
    if not isinstance(schema, dict):
        return ""
    fn = schema.get("function")
    return str((fn if isinstance(fn, dict) else {}).get("name") or "")


def _safe_active_plan(conversation_id: str) -> dict[str, Any] | None:
    if not conversation_id:
        return None
    try:
        from db import goal_plan_store
        return goal_plan_store.get_active_plan(conversation_id)
    except Exception as e:  # 存储读取失败降级：按无活动计划处理并留痕
        logger.warning("[strategy] 读取活动计划失败 cid=%s: %s", conversation_id, e)
        return None


def _is_user_approved(plan: dict[str, Any] | None) -> bool:
    return bool(
        plan
        and plan.get("status") in ("approved", "active")
        and plan.get("approved_by") == "user"
    )


def build_fanout_plan(ctx: RunContext) -> tuple[list[dict[str, Any]], list[str]]:
    """为 parallel_fanout 预扇出构造任务参数与「未绑定会话而未探测」的主机清单。

    跨机真实性红线：fanout_recon 的 target_host 若只有标签而 Worker 仍跑在当前
    ssh_session_id 上，就会把本机结果冒充成其他主机结果。因此只有确认绑定了独立
    ssh_session_id 的主机（metadata.host_session_map 提供或当前会话 target_host 明确
    匹配）才按机派发；提及但未绑定会话的 IP 明确列入未探测清单，绝不冒用当前会话。
    不足 2 台已绑定主机时退化为当前执行面上的 4 个正交只读维度并行扇出。
    """
    meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
    host_sessions: dict[str, str] = {}
    raw_map = meta.get("host_session_map")
    if isinstance(raw_map, dict):
        for h, sid in raw_map.items():
            hs, ss = str(h or "").strip(), str(sid or "").strip()
            if hs and ss:
                host_sessions[hs] = ss

    cur_sid = str(getattr(ctx, "ssh_session_id", "") or "").strip()
    cur_host = str(meta.get("target_host") or "").strip()
    if cur_sid and cur_host:
        host_sessions.setdefault(cur_host, cur_sid)

    task_text = str(getattr(ctx, "task", "") or "")
    task_ips = list(dict.fromkeys(
        ip for ip in _IPV4_RE.findall(task_text) if ip != "0.0.0.0"
    ))
    # 生产接线后 host_sessions 含用户所有在线终端会话；只对任务点名的已绑定主机扇出，
    # 不顺手巡检未被提及的会话。任务未点名任何主机（如纯主机名描述）才退回全部已绑定主机。
    if task_ips:
        target_hosts = [h for h in task_ips if h in host_sessions]
    else:
        mentioned = [h for h in sorted(host_sessions) if h and h in task_text]
        target_hosts = mentioned or sorted(host_sessions.keys())
    unbound_ips = [ip for ip in task_ips if ip not in host_sessions]

    tasks: list[dict[str, Any]] = []
    base_extra = f"所属用户总任务：{task_text[:400]}"
    if len(target_hosts) >= 2:
        for host in target_hosts[:MAX_FANOUT_TASKS]:
            tasks.append({
                "goal": (
                    f"对主机 {host} 执行只读综合巡检：CPU/内存/磁盘负载、关键进程、"
                    "监听端口与近期系统异常日志，给出关键证据与异常项"
                )[:2000],
                "target_host": host,
                "ssh_session_id": host_sessions[host],
                "extra_context": base_extra,
            })
        return tasks, unbound_ips

    dims = (
        ("系统负载与资源", "CPU 负载、内存/Swap 使用、磁盘空间与 IO 概况"),
        ("进程与服务状态", "高资源占用进程、关键服务存活与异常退出/重启迹象"),
        ("网络与端口连接", "监听端口、关键 TCP 连接状态与网络链路概况"),
        ("日志与内核事件", "近期系统/内核日志中的 ERROR、OOM、超时与崩溃线索"),
    )
    unbound_note = (
        f"（注意：{ '、'.join(unbound_ips) } 未绑定已建立的 SSH 会话，本子任务不在那些主机上执行）"
        if unbound_ips else ""
    )
    for title, desc in dims:
        item: dict[str, Any] = {
            "goal": f"{title}维度只读侦察：{desc}。只读工具取证，精炼汇报关键数值、异常与证据",
            "extra_context": (base_extra + unbound_note)[:4000],
        }
        if cur_sid:
            item["ssh_session_id"] = cur_sid
            if cur_host:
                item["target_host"] = cur_host
        tasks.append(item)
    return tasks, unbound_ips


class StrategyController:
    """单次 Driver.drive 生命周期的策略状态机（状态全可序列化进 ctx.metadata）。"""

    def __init__(self, ctx: RunContext, reins: Any = None) -> None:
        self.reins = reins
        base_pm = str(ctx.metadata.get("permission_mode") or "normal")
        self._base_permission_mode = base_pm
        # 计划只读档结束后恢复原模式；原值是 plan（用户手动选计划档或路由强制）时
        # 运行中途保持只读不放松，交由下一轮 gp_force_plan=False 的正常路由接手。
        self._restored_permission_mode = base_pm if base_pm in ("normal", "auto") else "plan"
        self._applied_strategy = ""
        self._phase = ""
        self._preexisting_awaiting_plan_id = ""
        self._plan_text_retries = 0
        self._fanout_prepared = False
        self._fanout_unbound_hosts: list[str] = []
        self.active = isinstance(ctx.metadata.get("route_decision"), dict) and bool(
            ctx.metadata["route_decision"].get("strategy")
        )
        if self.active:
            self.sync_route(ctx)

    @property
    def phase(self) -> str:
        return self._phase

    def sync_route(self, ctx: RunContext) -> None:
        """从 ctx.metadata["route_decision"] 同步当前拓扑策略（重路由时切换引擎阶段）。"""
        raw = ctx.metadata.get("route_decision")
        if not isinstance(raw, dict):
            self.active = False
            return
        name = str(raw.get("strategy") or "")
        if not name:
            self.active = False
            return
        self.active = True
        if name != self._applied_strategy:
            prev_phase = self._phase
            self._applied_strategy = name
            if name == ExecutionStrategy.PLAN_REPLAN.value:
                self._enter_plan_replan(ctx)
            else:
                # 非计划策略：若此前由本控制器锁过只读档则恢复原权限，react_direct 零干预
                if prev_phase in (_PHASE_PLANNING, _PHASE_REVIEW):
                    ctx.metadata["permission_mode"] = self._restored_permission_mode
                self._phase = name
                ctx.metadata["strategy_phase"] = self._phase
        if self._phase and raw.get("phase") != self._phase:
            raw["phase"] = self._phase

    def _enter_plan_replan(self, ctx: RunContext) -> None:
        ensure_goal_plan_reins(self.reins)
        plan = _safe_active_plan(ctx.conversation_id)
        self._plan_text_retries = 0
        if _is_user_approved(plan):
            self._phase = _PHASE_EXECUTING
            ctx.metadata["permission_mode"] = self._restored_permission_mode
            self._preexisting_awaiting_plan_id = ""
        elif plan and plan.get("status") == "awaiting_approval":
            # run 开始前已在等待批准：用户可能只是在追问计划风险/细节，不能立刻截停
            self._phase = _PHASE_REVIEW
            self._preexisting_awaiting_plan_id = str(plan.get("plan_id") or "")
            ctx.metadata["permission_mode"] = "plan"
        else:
            self._phase = _PHASE_PLANNING
            self._preexisting_awaiting_plan_id = ""
            ctx.metadata["permission_mode"] = "plan"
        ctx.metadata["strategy_phase"] = self._phase
        ctx.metadata["route_stop_reason"] = ""

    def filter_tools(
        self, ctx: RunContext, tools_schema: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """按当前策略阶段裁剪传给 LLM 的工具 schema（PlanModeGuard 仍是第二道硬闸）。"""
        if not self.active:
            return tools_schema
        if (
            self._applied_strategy == ExecutionStrategy.PLAN_REPLAN.value
            and self._phase in (_PHASE_PLANNING, _PHASE_REVIEW)
        ):
            return [
                s for s in tools_schema
                if _schema_tool_name(s) in _PLAN_SCHEMA_TOOLS
            ]
        return tools_schema

    def inject_guidance(self, ctx: RunContext, messages: list[dict[str, Any]]) -> None:
        """向本轮局部 messages 注入策略纪律（不写回 ctx.messages，避免逐轮累积）。"""
        if not self.active:
            return
        text = ""
        if self._applied_strategy == ExecutionStrategy.PLAN_REPLAN.value:
            text = {
                _PHASE_PLANNING: _PLANNING_GUIDE,
                _PHASE_REVIEW: _REVIEW_GUIDE,
                _PHASE_EXECUTING: _EXECUTING_GUIDE,
            }.get(self._phase, "")
        elif self._applied_strategy == ExecutionStrategy.PARALLEL_FANOUT.value:
            unbound = self._fanout_unbound_hosts
            parts = [
                "[策略引擎 · 并行扇出协调] 系统已在循环前按 parallel_fanout 策略自动执行了一次"
                " fanout_recon 并发只读侦察，其结果已在上方工具返回中。请基于这些真实产物做"
                "交叉核对与综合结论，只针对未覆盖的关键缺口补充少量只读工具调用；子任务失败/"
                "超时或未验证项必须如实标出，严禁把猜测或未跑主机写成已确认事实。"
            ]
            if unbound:
                parts.append(
                    "以下任务提及的 IP 未确认绑定独立 SSH 会话，系统未冒充当前会话去探测它们："
                    + "、".join(unbound)
                    + "。如需巡检这些主机，请明确告知用户需先建立对应会话/授权连接。"
                )
            text = "\n".join(parts)
        if text:
            messages.append({"role": "user", "content": text})

    def initial_fanout_call(
        self, ctx: RunContext, tools_schema: list[dict[str, Any]],
    ) -> ToolCall | None:
        """parallel_fanout 循环前合成一次 fanout_recon 调用（幂等，只准备一次）。"""
        if not self.active or self._applied_strategy != ExecutionStrategy.PARALLEL_FANOUT.value:
            return None
        if self._fanout_prepared or ctx.metadata.get("_strategy_fanout_done"):
            return None
        self._fanout_prepared = True
        ctx.metadata["_strategy_fanout_done"] = True
        names = {_schema_tool_name(s) for s in tools_schema}
        if not ctx.config.enable_tools or ctx.config.supports_tool_calling is False or "fanout_recon" not in names:
            ctx.metadata["strategy_fallback"] = "fanout_recon_unavailable"
            logger.warning(
                "parallel_fanout 策略 fanout_recon 不可用（enable_tools=%s），回退主 ReAct (run=%s)",
                ctx.config.enable_tools, ctx.run_id,
            )
            return None
        tasks, unbound = build_fanout_plan(ctx)
        self._fanout_unbound_hosts = list(unbound)
        ctx.metadata["fanout_unbound_hosts"] = list(unbound)
        return ToolCall(
            id=f"fanout_pre_{str(ctx.run_id)[:12]}",
            name="fanout_recon",
            args={"tasks": tasks},
        )

    def check_turn_end(self, ctx: RunContext, *, after_tools: bool) -> StrategyDirective:
        """决定本轮后是否停批 / 纠偏续跑 / 恢复常规收尾。

        只有 plan_replan 会返回非 continue；react_direct / parallel_fanout / 未启用
        策略一律返回 continue，把完成自检与 CompletionGuard 原样留给 Driver。
        """
        if not self.active or self._applied_strategy != ExecutionStrategy.PLAN_REPLAN.value:
            return StrategyDirective()
        if self._phase == _PHASE_AWAITING:
            return StrategyDirective()

        plan = _safe_active_plan(ctx.conversation_id)
        approved_active = _is_user_approved(plan)
        if approved_active and self._phase in (_PHASE_PLANNING, _PHASE_REVIEW):
            # 用户在 run 进行中通过 REST 点了批准：立即解除只读、恢复完整执行拓扑
            self._phase = _PHASE_EXECUTING
            ctx.metadata["permission_mode"] = self._restored_permission_mode
            ctx.metadata["strategy_phase"] = self._phase
            self._stamp_plan_metadata(ctx, plan)
            return StrategyDirective()
        if self._phase == _PHASE_EXECUTING:
            if approved_active:
                return StrategyDirective()
            # 执行中的计划被用户重置/废弃：立即回落只读重新规划，防越权写
            self._phase = _PHASE_PLANNING
            self._preexisting_awaiting_plan_id = ""
            self._plan_text_retries = 0
            ctx.metadata["strategy_phase"] = self._phase

        # 规划 / 待批准答疑两种只读相位：权限模式双保险再确认
        ctx.metadata["permission_mode"] = "plan"
        plan_id = str(plan.get("plan_id") or "") if plan else ""
        if (
            plan
            and plan.get("status") == "awaiting_approval"
            and plan_id
            and plan_id != self._preexisting_awaiting_plan_id
        ):
            return self._stop_awaiting_approval(ctx, plan)

        if self._phase == _PHASE_REVIEW:
            # 对已有待批计划的追问：工具调研完继续推理；纯文本回复即正常结束（不经完成裁决）
            return StrategyDirective() if after_tools else StrategyDirective(
                action="complete", reason="done")

        # 纯规划相位：模型纯文本不交计划 → 有界纠偏，超限安全停机
        if after_tools:
            return StrategyDirective()
        if (
            self._plan_text_retries < MAX_PLAN_TEXT_RETRIES
            and (int(ctx.iteration or 0) + 1) < int(ctx.config.max_iterations or 0)
        ):
            self._plan_text_retries += 1
            return StrategyDirective(action="retry", prompt=_RETRY_PROMPT)

        note = (
            "\n\n---\n【未产出可批准计划】系统已完成多轮只读调研与有界纠偏，但本轮仍未能形成"
            "可调用的 plan_propose 结构化计划。已按只读保护安全停止，未执行任何变更操作。"
            "你可以补充更明确的目标/约束后重新发起，或切换手动模式指定下一步。"
        )
        self._phase = "plan_not_produced"
        ctx.metadata["strategy_phase"] = self._phase
        ctx.metadata["route_stop_reason"] = "plan_not_produced"
        return self._stop_directive(ctx, note, reason="plan_not_produced")

    def _stamp_plan_metadata(self, ctx: RunContext, plan: dict[str, Any] | None) -> None:
        if plan:
            ctx.metadata["_gp_plan_id"] = str(plan.get("plan_id") or "")
            ctx.metadata["_gp_plan_version"] = int(plan.get("version") or 0)

    def _stop_awaiting_approval(
        self, ctx: RunContext, plan: dict[str, Any],
    ) -> StrategyDirective:
        self._phase = _PHASE_AWAITING
        self._stamp_plan_metadata(ctx, plan)
        ctx.metadata["strategy_phase"] = self._phase
        ctx.metadata["route_stop_reason"] = "awaiting_plan_approval"
        version = int(plan.get("version") or 1)
        note = (
            f"\n\n---\n【计划已提交，等待批准】已生成执行计划 v{version} 并进入「等待批准」状态。"
            "当前处于只读保护，尚未执行任何变更操作。请在计划卡片中审阅并点击「批准」；"
            "批准后目标将转入自动推进，按计划步骤执行并在受阻时生成重规划提案供你确认。"
        )
        return self._stop_directive(ctx, note, reason="awaiting_plan_approval")

    def _stop_directive(
        self, ctx: RunContext, note: str, *, reason: str,
    ) -> StrategyDirective:
        events: list[TraceEvent] = []
        snap_ev = build_snapshot_event(ctx)
        if snap_ev is not None:
            events.append(snap_ev)
        events.append(TraceEvent(
            kind="content", source="strategy_engine", run_id=ctx.run_id,
            iteration=max(0, int(ctx.iteration or 0)), payload={"content": note},
        ))
        return StrategyDirective(
            action="stop", reason=reason, content_extra=note, events=events)
