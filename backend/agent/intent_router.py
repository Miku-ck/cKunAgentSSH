"""执行策略路由层 — 把意图识别结果映射为运行拓扑建议（M0）。

与 intention.py 的分工：
- intention.py 负责「这个任务是什么性质、多复杂」，产出 IntentionResult；
- 本模块负责「该用什么执行拓扑」（直接 ReAct / 计划-执行-重规划 / 多主机只读扇出），
  并附带运行时重路由（should_reroute）的滞回保护。

为什么路由逻辑独立成新模块而不写进 intention.py：
- intention.py 已 788 行，逼近 800 行门禁；且路由属于「控制流决策」而非「文本特征分类」；
- 路由决策写入 ctx.metadata["route_decision"] 并随 intention SSE 透出，由主引擎
  harness/strategy_engine.py 的 StrategyController 消费做强制拓扑分叉：
  react_direct 直通 ReAct、plan_replan 锁定只读规划档并在提案后停批、
  parallel_fanout 预扇出只读 Worker 后由主循环综合。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, TYPE_CHECKING

from agent.intention_lexicon import IntentionLevel, TaskType

logger = logging.getLogger(__name__)

if TYPE_CHECKING:  # 避免运行期循环 import
    from agent.intention import IntentionResult

# 单次 run 内运行路由允许被动态升级的次数上限：防抖动（ReAct ↔ Plan 反复横跳）
MAX_ROUTE_SWITCHES = 2
# 连续失败达到该次数触发运行路由升级（观察-行动型任务失败本身正常，连败才说明策略失配）
REROUTE_FAILURE_THRESHOLD = 3
# 实际迭代数超过预估步骤数多少倍仍无收敛迹象时触发升级
REROUTE_ITERATION_MULTIPLIER = 3
# 多主机只读扇出的最小主机数门槛
FANOUT_MIN_HOSTS = 3

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HOST_COUNT_RE = re.compile(r"(\d{1,4})\s*台(?:主机|服务器|机器|设备|节点)?")
# 多步骤顺序连接信号：用于在 moderate 档里区分「短链多步」与「长链计划」
_STEP_CONNECTORS = ("然后", "接着", "随后", "再", "步骤", "并且", "同时", ";", "；")


class ExecutionStrategy(str, Enum):
    """执行拓扑策略 — 序列化值与前端 AgentExecutionStrategy 同源"""

    REACT_DIRECT = "react_direct"
    PLAN_REPLAN = "plan_replan"
    PARALLEL_FANOUT = "parallel_fanout"


@dataclass(frozen=True)
class RouteDecision:
    """一次路由判定结果（不可变：升级时 replace 生成新实例，便于审计对比）"""

    strategy: ExecutionStrategy
    confidence: float
    reason_codes: list[str] = field(default_factory=list)
    estimated_steps: int = 1
    host_count: int = 1
    is_change: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy.value,
            "confidence": round(self.confidence, 4),
            "reason_codes": list(self.reason_codes),
            "estimated_steps": self.estimated_steps,
            "host_count": self.host_count,
            "is_change": self.is_change,
        }


def estimate_host_count(task_text: str, ssh_session_id: str = "") -> int:
    """从任务文本估计目标主机数量（用于识别批量巡检类任务）。

    显式「N 台机器」与 IP 列表取较大者；都没有但有当前会话时按单机 1 处理，
    保证单机用户描述里不写「1 台」也不会被低估成 0。
    """
    text = task_text or ""
    ips = {ip for ip in _IPV4_RE.findall(text) if not ip.startswith("0.")}
    max_declared = 0
    for m in _HOST_COUNT_RE.finditer(text):
        max_declared = max(max_declared, int(m.group(1)))
    base = 1 if (ssh_session_id or text) else 0
    return max(base, max_declared, len(ips))


def _estimate_steps(level: IntentionLevel, task_text: str) -> int:
    text = task_text or ""
    base = {
        IntentionLevel.TRIVIAL: 1,
        IntentionLevel.SIMPLE: 1,
        IntentionLevel.MODERATE: 3,
        IntentionLevel.COMPLEX: 5,
        IntentionLevel.DEBUG: 2,
    }.get(level, 1)
    hits = sum(text.count(c) for c in _STEP_CONNECTORS)
    return min(20, base + min(4, max(0, hits - 1)))


def route_task(
    intention: "IntentionResult",
    task_text: str = "",
    host_count: int = 1,
) -> RouteDecision:
    """L0 规则路由（零额外 LLM 调用、纯函数）。"""
    level = intention.level
    task_type = intention.task_type
    is_change = bool(intention.is_change)
    estimated = _estimate_steps(level, task_text)
    conf = float(getattr(intention, "confidence", 0.5) or 0.0)

    def make(strategy: ExecutionStrategy, code: str) -> RouteDecision:
        return RouteDecision(
            strategy=strategy,
            confidence=max(0.0, min(1.0, conf)),
            reason_codes=[code],
            estimated_steps=estimated,
            host_count=max(0, int(host_count)),
            is_change=is_change,
        )

    if task_type == TaskType.CONVERSATION:
        return make(ExecutionStrategy.REACT_DIRECT, "conversation_direct")
    # debug 的本质是「看一眼结果再决定下一步看什么」，强行排静态线性计划反而束缚排查
    if level == IntentionLevel.DEBUG or task_type == TaskType.DEBUG:
        return make(ExecutionStrategy.REACT_DIRECT, "debug_observe_loop")
    if host_count >= FANOUT_MIN_HOSTS and not is_change:
        return make(ExecutionStrategy.PARALLEL_FANOUT, "multi_host_readonly_fanout")
    if level in (IntentionLevel.TRIVIAL, IntentionLevel.SIMPLE):
        return make(ExecutionStrategy.REACT_DIRECT, "lightweight_direct")
    if level == IntentionLevel.COMPLEX:
        return make(ExecutionStrategy.PLAN_REPLAN, "complex_plan_replan")
    if level == IntentionLevel.MODERATE and estimated >= 4 and conf >= 0.6:
        return make(ExecutionStrategy.PLAN_REPLAN, "moderate_long_chain_plan")
    return make(ExecutionStrategy.REACT_DIRECT, "moderate_default_react")


def should_reroute(
    current: RouteDecision,
    *,
    iteration: int,
    consecutive_failures: int,
    open_step_count: int = 0,
    switch_count: int = 0,
) -> RouteDecision | None:
    """L2 运行时重路由（带滞回）：只升级、不降级，超限后锁死。

    - 已处于 PLAN_REPLAN 不再变更：运行中途把计划模式突然降回 react_direct 会让模型
      失去步骤锚；锁死交给外层 Controller / 用户在 M1 处理。
    - 达到切换次数上限后返回 None，防止在两种策略间反复抖动烧 token。
    """
    if switch_count >= MAX_ROUTE_SWITCHES:
        return None
    if current.strategy == ExecutionStrategy.PLAN_REPLAN:
        return None

    reasons: list[str] = []
    if consecutive_failures >= REROUTE_FAILURE_THRESHOLD:
        reasons.append("consecutive_tool_failures")
    threshold = max(6, current.estimated_steps * REROUTE_ITERATION_MULTIPLIER)
    if iteration >= threshold and (open_step_count != 0 or iteration >= 2 * threshold):
        reasons.append("iteration_overrun")
    if not reasons:
        return None
    return replace(
        current,
        strategy=ExecutionStrategy.PLAN_REPLAN,
        reason_codes=[*current.reason_codes, *reasons],
    )


def _consecutive_tool_failures(tool_calls_log: list[dict[str, Any]]) -> int:
    """从 tool_calls_log 尾部数连续 success is False 的条目（跳过未回填 None）。"""
    count = 0
    for entry in reversed(tool_calls_log or []):
        flag = entry.get("success")
        if flag is None:
            continue
        if flag is False:
            count += 1
        else:
            break
    return count


def clamp_reasoning_budget(budget: int | None, model_max: int | None) -> int | None:
    """意图预算不得超过模型配置上限（原 driver 内联逻辑外提，行为逐字一致）。"""
    if budget is not None and model_max is not None:
        return min(budget, model_max)
    if model_max is not None:
        return model_max
    return budget


def apply_initial_intention(
    ctx: Any, intention: "IntentionResult", model_max_reasoning: int | None,
) -> dict[str, Any]:
    """首轮意图落地：预算钳制 + allow_planning_phase + 初始路由，返回事件 payload。"""
    ctx.config.max_reasoning_tokens = clamp_reasoning_budget(
        intention.reasoning_budget, model_max_reasoning)
    ctx.config.allow_planning_phase = intention.allow_planning_phase
    route = route_task(intention, ctx.task, estimate_host_count(ctx.task, ctx.ssh_session_id))
    ctx.metadata["intention"] = intention.to_dict()
    ctx.metadata["route_decision"] = route.to_dict()
    ctx.metadata.setdefault("route_switch_count", 0)
    return {**intention.to_dict(), "route": route.to_dict()}


def build_reclassified_payload(
    ctx: Any, intention: "IntentionResult", old_level: str,
) -> dict[str, Any]:
    """重分类 payload：刷新意图元数据并检查是否需要运行时策略升级。"""
    fresh_route = route_task(intention, ctx.task, estimate_host_count(ctx.task, ctx.ssh_session_id))
    prev_raw = ctx.metadata.get("route_decision") or {}
    route = fresh_route
    if (str(prev_raw.get("strategy") or "") == ExecutionStrategy.PLAN_REPLAN.value
            and fresh_route.strategy == ExecutionStrategy.REACT_DIRECT):
        # 运行期已升到计划策略后保持粘性：不被单轮意图重分类降回 react_direct 再触发重复升级计数
        route = replace(
            fresh_route, strategy=ExecutionStrategy.PLAN_REPLAN,
            reason_codes=[*fresh_route.reason_codes, "sticky_plan_route"],
        )
    switches = int(ctx.metadata.get("route_switch_count") or 0)
    # 运行时信号（连败/迭代超支）在本轮重分类结果之上再判一次升级；只升不降、受上限约束
    upgraded = should_reroute(
        route,
        iteration=int(ctx.iteration or 0),
        consecutive_failures=_consecutive_tool_failures(ctx.tool_calls_log),
        open_step_count=1,
        switch_count=switches,
    )
    if upgraded is not None and upgraded.strategy != route.strategy:
        route = upgraded
        switches += 1
        ctx.metadata["route_switch_count"] = switches

    ctx.metadata["intention"] = intention.to_dict()
    ctx.metadata["route_decision"] = route.to_dict()
    return {
        **intention.to_dict(),
        "route": route.to_dict(),
        "reclassified": True,
        "previous_level": old_level,
    }


def maybe_runtime_reroute(ctx: Any) -> dict[str, Any] | None:
    """非重分类轮也检查运行期升级信号（连败/迭代超支），命中时立即改写 route_decision。

    与 build_reclassified_payload 共用 should_reroute 滞回（只升不降、plan_replan 粘性、
    MAX_ROUTE_SWITCHES 封顶）；已升级过时返回 None，绝不重复累加 route_switch_count。
    返回非空 dict 可直接作为 intention SSE 的 payload（复用既有事件类型）。
    """
    raw = ctx.metadata.get("route_decision")
    if not isinstance(raw, dict) or not raw.get("strategy"):
        return None
    try:
        current = RouteDecision(
            strategy=ExecutionStrategy(str(raw["strategy"])),
            confidence=float(raw.get("confidence") or 0.0),
            reason_codes=list(raw.get("reason_codes") or []),
            estimated_steps=int(raw.get("estimated_steps") or 1),
            host_count=int(raw.get("host_count") or 1),
            is_change=bool(raw.get("is_change") or False),
        )
    except (TypeError, ValueError):
        return None
    switches = int(ctx.metadata.get("route_switch_count") or 0)
    upgraded = should_reroute(
        current,
        iteration=int(ctx.iteration or 0),
        consecutive_failures=_consecutive_tool_failures(ctx.tool_calls_log),
        open_step_count=1,
        switch_count=switches,
    )
    if upgraded is None or upgraded.strategy == current.strategy:
        return None
    ctx.metadata["route_switch_count"] = switches + 1
    route_dict = upgraded.to_dict()
    ctx.metadata["route_decision"] = route_dict
    intention = ctx.metadata.get("intention")
    payload: dict[str, Any] = dict(intention) if isinstance(intention, dict) else {}
    payload["route"] = route_dict
    payload["reclassified"] = True
    payload["previous_level"] = str(intention.get("level") or "") if isinstance(intention, dict) else ""
    return payload


def headless_readonly_route(task_text: str, ssh_session_id: str = "") -> dict[str, Any] | None:
    """无人值守入口（T5）只读扇出路由：仅当规则路由为 parallel_fanout 时返回 route dict。

    无人可批准计划 → plan_replan 永不在此启用（返回 None 保持原 headless 拓扑零差异）；
    只放行「多主机、非变更」的只读扇出：StrategyController 消费后仅预执行只读
    fanout_recon（子 Worker 只持 READONLY_TOOLS），不会进入等待批准态。
    """
    text = task_text or ""
    host_count = estimate_host_count(text, ssh_session_id)
    if host_count < FANOUT_MIN_HOSTS:
        return None
    from agent.intention import classify
    try:
        intention = classify(text)
    except Exception as e:  # 分类异常降级为原无头路径（不加路由，不阻断任务）
        logger.warning("无头路由分类失败（保持原拓扑）: %s", e)
        return None
    route = route_task(intention, text, host_count)
    if route.strategy != ExecutionStrategy.PARALLEL_FANOUT:
        return None
    return route.to_dict()
