"""任务内即时反思（L2 轻量自检）— PRE_ITERATION 有界 LLM 自检。

与 observation_check（L1 确定性校验，零 LLM）的分工：本模块只在中等/复杂
任务的执行过程中，把最近若干轮的工具进展与确定性观测信号交给一次轻量 LLM
调用，判断「是否偏离目标 / 是否陷入无效重复」，并把结论作为一条 user 角色的
[即时反思] 提示注入下一轮 messages。

硬约束（全部在模块内自门控，不改 driver 主循环）：
- 有界调用：每 run 最多 config.in_run_reflection_max_calls 次（默认 2），
  每次超时 config.in_run_reflection_timeout_s（默认 8s）、max_tokens 300；
- 只对 moderate / complex 任务生效（读 ctx.metadata["intention"]["level"]）；
- 严格输出协议（VERDICT / DIAGNOSIS / NEXT），仅 DRIFT / STUCK 才注入提示，
  ON_TRACK 不注入（避免无意义 token 膨胀）；
- fail-open：超时 / 异常 / 解析失败一律静默跳过，绝不阻塞或打断 run；
- 外部文本（任务、工具参数、输出、错误）全部经 prompt_safety 清洗，防提示注入；
- 结论同时记一条 thought Span（已有 span 类型，不新增 SSE 事件类型）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from agent.prompt_safety import clean_memory_item, sanitize_prompt_field

from .contracts import ReinDecision, ReinPoint, RunContext
from .observation_check import recent_observation_signals

logger = logging.getLogger(__name__)

# ctx.metadata 键
META_CALLS = "in_run_reflection_calls"
META_LAST_ITER = "in_run_reflection_last_iteration"
META_LAST_VERDICT = "in_run_reflection_last_verdict"

_ELIGIBLE_LEVELS = frozenset({"moderate", "complex"})
_MIN_ITERATION = 2          # 至少执行 3 轮（iteration 从 0 起）后才值得自检
_BASELINE_ITERATION = 3     # 首次无异常时在第 4 轮做一次基线自检
_PERIOD = 4                 # 已自检过之后的常规间隔
_MAX_TOKENS = 300
_MATERIAL_CHARS = 2400
_DIAGNOSIS_LIMIT = 180
_NEXT_LIMIT = 220

_IN_RUN_PROMPT = (
    "你是一名执行过程中的实时复盘助手。根据下面的执行进展，判断当前是否偏离任务目标、"
    "是否陷入无效重复或错误路径。只输出以下三行，严格使用该格式，不要任何额外解释：\n"
    "VERDICT: ON_TRACK 或 DRIFT 或 STUCK\n"
    "DIAGNOSIS: 一句话说明判断依据（引用具体工具或报错）\n"
    "NEXT: 一句话给出下一步最值得做的具体动作（VERDICT 为 ON_TRACK 时可留空）\n\n"
    "[任务]\n{task}\n\n"
    "[当前轮次]\n第 {iteration} 轮 / 上限 {max_iterations} 轮\n\n"
    "[近期执行进展]\n{material}"
)

_VERDICT_RE = re.compile(r"VERDICT\s*[:：]\s*(ON_TRACK|DRIFT|STUCK)", re.IGNORECASE)
_DIAG_RE = re.compile(r"DIAGNOSIS\s*[:：]\s*(.+)", re.IGNORECASE)
_NEXT_RE = re.compile(r"NEXT\s*[:：]\s*(.+)", re.IGNORECASE)


@dataclass
class InRunReflectionResult:
    verdict: str
    diagnosis: str = ""
    next_step: str = ""
    raw: str = ""

    def injection_text(self) -> str:
        """生成注入下一轮的用户消息正文（已清洗）；无需注入返回空串。"""
        if self.verdict == "ON_TRACK":
            return ""
        diag = sanitize_prompt_field(self.diagnosis)[:_DIAGNOSIS_LIMIT]
        nxt = sanitize_prompt_field(self.next_step)[:_NEXT_LIMIT]
        if not diag and not nxt:
            return ""
        parts = ["[即时反思] 执行过程自检："]
        if diag:
            parts.append(f"诊断：{diag}")
        if nxt:
            parts.append(f"下一步：{nxt}")
        parts.append("（这是系统自动自检提示，请结合已有观测自行判断，不要原样重复已失败的调用。）")
        return " ".join(parts)


def _first_line(text: str) -> str:
    lines = str(text or "").strip().splitlines()
    return lines[0].strip()[:400] if lines else ""


def parse_reflection(text: str) -> Optional[InRunReflectionResult]:
    """解析严格三行协议；缺少 VERDICT 视为无效输出（返回 None）。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    m_v = _VERDICT_RE.search(raw)
    if not m_v:
        return None
    verdict = m_v.group(1).upper()
    m_d = _DIAG_RE.search(raw)
    m_n = _NEXT_RE.search(raw)
    diagnosis = _first_line(m_d.group(1) if m_d else "")
    next_step = _first_line(m_n.group(1) if m_n else "")
    return InRunReflectionResult(
        verdict=verdict, diagnosis=diagnosis, next_step=next_step, raw=raw[:2000],
    )


def _one_line(text: Any, limit: int) -> str:
    cleaned = clean_memory_item(str(text or ""))
    if len(cleaned) > limit:
        return cleaned[:limit] + "…"
    return cleaned


def _tool_args_brief(args: Any) -> str:
    try:
        raw = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        raw = str(args)
    return _one_line(raw, 100)


def build_reflection_material(ctx: RunContext) -> str:
    """拼装近期执行进展（最近工具调用 + 观测信号 + 错误/警告），总长有界。"""
    calls = ctx.tool_calls_log or []
    lines: list[str] = []
    for tc in calls[-8:]:
        succ = tc.get("success")
        verdict = "成功" if succ else ("失败" if succ is False else "未记录")
        detail = tc.get("error") or tc.get("result") or tc.get("output") or ""
        line = (
            f"- 第{tc.get('iteration', '?')}轮 {tc.get('tool', '?')}"
            f"({_tool_args_brief(tc.get('args'))}) -> {verdict}"
        )
        if detail:
            line += f"：{_one_line(detail, 120)}"
        lines.append(line)
    signals = recent_observation_signals(ctx)
    sig_text = (
        f"连续失败={signals['consecutive_failures']}，"
        f"同签名连续调用={signals['repeat_calls']}，"
        f"已触发局部修正类型={signals['corrections']}"
    )
    parts = []
    if lines:
        parts.append("[最近工具调用]\n" + "\n".join(lines))
    parts.append(f"[确定性观测信号]\n{sig_text}")
    if ctx.errors:
        parts.append("[错误]\n" + "\n".join(_one_line(e, 160) for e in ctx.errors[-3:]))
    if ctx.warnings:
        parts.append("[警告]\n" + "\n".join(_one_line(w, 160) for w in ctx.warnings[-2:]))
    text = "\n\n".join(parts)
    if len(text) > _MATERIAL_CHARS:
        text = text[:_MATERIAL_CHARS - 1] + "…"
    return text


def _intention_level(ctx: RunContext) -> str:
    meta = ctx.metadata or {}
    intention = meta.get("intention")
    if isinstance(intention, dict):
        level = intention.get("level")
        if isinstance(level, str):
            return level.lower()
    return ""


def should_reflect(ctx: RunContext) -> bool:
    """判断本轮 PRE_ITERATION 是否触发即时反思（纯函数式判定，无副作用）。"""
    cfg = ctx.config
    if not getattr(cfg, "in_run_reflection_enabled", False):
        return False
    max_calls = int(getattr(cfg, "in_run_reflection_max_calls", 2) or 0)
    if max_calls <= 0:
        return False
    meta = ctx.metadata or {}
    calls = int(meta.get(META_CALLS) or 0)
    if calls >= max_calls:
        return False
    iteration = int(getattr(ctx, "iteration", 0) or 0)
    if iteration < _MIN_ITERATION:
        return False
    if _intention_level(ctx) not in _ELIGIBLE_LEVELS:
        return False
    if not (ctx.tool_calls_log or []):
        return False
    if not (ctx.llm_base_url and ctx.llm_model):
        return False
    last_iter = int(meta.get(META_LAST_ITER) if meta.get(META_LAST_ITER) is not None else -99)
    if last_iter >= iteration:
        return False
    signals = recent_observation_signals(ctx)
    anomalous = (
        signals["consecutive_failures"] >= 2
        or signals["repeat_calls"] >= 2
        or signals["corrections"] >= 1
    )
    if anomalous:
        return True
    if calls == 0:
        return iteration >= _BASELINE_ITERATION
    return iteration - last_iter >= _PERIOD


async def _call_reflection_llm(ctx: RunContext, prompt: str) -> str:
    from agent.harness.llm_client import StreamLLMClient

    llm = StreamLLMClient(base_url=ctx.llm_base_url, api_key=ctx.llm_api_key)
    timeout = float(getattr(ctx.config, "in_run_reflection_timeout_s", 8.0) or 8.0)
    out = await asyncio.wait_for(
        llm.call(
            messages=[{"role": "user", "content": prompt}],
            tools=[],
            model=ctx.llm_model,
            temperature=0.1,
            max_tokens=_MAX_TOKENS,
            enable_thinking=False,
        ),
        timeout=max(0.05, timeout),
    )
    return str(getattr(out, "content", "") or "")


def _record_thought(ctx: RunContext, result: InRunReflectionResult) -> None:
    try:
        from agent_trace.runtime import record_thought_span

        record_thought_span(
            ctx, "in_run.reflection",
            f"VERDICT={result.verdict} DIAGNOSIS={result.diagnosis} NEXT={result.next_step}",
            meta={"verdict": result.verdict, "source": "in_run_reflection"},
        )
    except Exception as e:
        logger.debug("即时反思 thought Span 记录失败（跳过）: %s", e)


@dataclass
class InRunReflectionRein:
    """任务内即时反思拦截器（PRE_ITERATION，priority 15）。"""
    point: ReinPoint = field(default=ReinPoint.PRE_ITERATION, init=False)
    priority: int = field(default=15, init=False)

    async def check(self, ctx: RunContext) -> ReinDecision:
        if not should_reflect(ctx):
            return ReinDecision()
        meta = ctx.metadata
        # 先记账再调用：超时/异常同样消耗本次预算，保证每 run 调用次数硬上界
        meta[META_CALLS] = int(meta.get(META_CALLS) or 0) + 1
        meta[META_LAST_ITER] = int(getattr(ctx, "iteration", 0) or 0)
        try:
            prompt = _IN_RUN_PROMPT.format(
                task=sanitize_prompt_field(ctx.task)[:600],
                iteration=int(getattr(ctx, "iteration", 0) or 0),
                max_iterations=int(getattr(ctx.config, "max_iterations", 0) or 0),
                material=build_reflection_material(ctx),
            )
            raw = await _call_reflection_llm(ctx, prompt)
            parsed = parse_reflection(raw)
            if parsed is None:
                logger.debug("即时反思输出无法解析，跳过注入 (run=%s)", ctx.run_id)
                return ReinDecision()
            meta[META_LAST_VERDICT] = parsed.verdict
            _record_thought(ctx, parsed)
            text = parsed.injection_text()
            if not text:
                return ReinDecision()
            logger.info(
                "即时反思注入 (run=%s, iteration=%s, verdict=%s)",
                ctx.run_id, meta.get(META_LAST_ITER), parsed.verdict,
            )
            return ReinDecision(inject_messages=[{"role": "user", "content": text}])
        except Exception as e:
            # fail-open：即时反思是增强信号，超时/异常不能影响主循环
            logger.debug("即时反思失败（静默跳过，run=%s）: %s", ctx.run_id, e)
            return ReinDecision()


__all__ = [
    "InRunReflectionRein",
    "InRunReflectionResult",
    "META_CALLS",
    "META_LAST_ITER",
    "META_LAST_VERDICT",
    "build_reflection_material",
    "parse_reflection",
    "should_reflect",
]
