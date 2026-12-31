"""受限 Worker 通用 ReAct 治理循环内核（spawn_subagent 与 WorkerPool 共用同一实现）。

与 spawn_subagent 完全同源的安全契约：
- 每次工具调用先过主 run 的同一套 Reins（PRE/POST），再由 Saddle 沙箱执行；
- 工具白名单双重封死：LLM schema 面过滤 + 本地执行前复查（白名单外绝不进 Saddle）；
- 无独立审批通道：需要审批被 PRE 拦截的调用直接作为拦截结果回给子模型换路；
- token 实时计入主 run CostTracker（若提供），并可上报共享预算账本 budget_guard；
- 总墙钟由外层 asyncio.wait_for 强制兜底（修复旧 meta.timeout 只声明不消费的问题）；
- 失败诚实返回：异常/超时/空内容一律产出非 completed 的 WorkerArtifact（错误信息在
  error 字段），由薄壳决定转异常还是作为 Artifact 汇报，绝不把失败说明伪装成结论。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable, Iterable, Optional

from agent.harness.contracts import READONLY_TOOLS, AgentConfig, ReinPoint, RunContext
from agent.remote_protocol import has_exit_sentinel, remote_parts
from agent.workers.contracts import WorkerArtifact
from prompts import SSH_MODE

logger = logging.getLogger(__name__)

MAX_WORKER_TOKENS_PER_TURN = 4096
DEFAULT_MAX_ITERATIONS = 6
DEFAULT_LLM_TIMEOUT = 120.0
DEFAULT_TOTAL_BUDGET = 420.0
MAX_RESULT_CHARS = 6000


def _args_to_json(args: dict) -> str:
    try:
        return json.dumps(args or {}, ensure_ascii=False)
    except Exception:
        return "{}"


def truncate_summary(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return (
        text[:head]
        + f"\n…[子 Agent 结论过长已截断，原文 {len(text)} 字符]…\n"
        + text[-tail:]
    )


def worker_system_prompt(base_prompt: str, has_tools: bool, kind: str = "recon") -> str:
    lines = [base_prompt.strip()]
    if not has_tools:
        lines.append("\n[任务约束] 本次未装配工具，请直接基于任务描述与上下文推理作答。")
    elif kind == "recon":
        lines.append(
            "\n[侦察约束] 你是一个受限侦察 Agent，只能使用提供的只读观测工具"
            "（查看系统状态/进程/端口/日志/文件），没有任何写入或命令执行能力。"
            "请围绕任务做必要的观测后，用一段结构化中文给出结论："
            "关键事实 → 判断依据（引用具体观测数据）→ 不确定项。"
            "原始输出不要整段照抄，提炼与结论相关的部分。"
        )
    else:
        lines.append(
            "\n[执行约束] 你只能调用本次白名单内的工具；每次调用都会经过权限与安全治理链。"
            "若工具调用被审批或策略拦截，不得尝试等价绕过，应换用允许的手段或如实上报受阻。"
            "完成后输出简洁结论：已完成动作与证据 → 未完成项。"
        )
    return "\n".join(lines)


def record_tokens(tool_ctx: Any, llm_out: Any) -> None:
    tracker = getattr(tool_ctx, "cost_tracker", None) if tool_ctx is not None else None
    if tracker is None or not hasattr(llm_out, "prompt_tokens"):
        return
    try:
        tracker.record_llm_call(
            getattr(llm_out, "prompt_tokens", 0) or 0,
            getattr(llm_out, "completion_tokens", 0) or 0,
        )
    except Exception as e:
        logger.debug("Worker token 记录失败（忽略）: %s", e)


def resolve_subagent_model_config() -> Optional[dict]:
    """读默认模型未脱敏配置（SSH 档 → 全局档 → 任意可用）；异常如实上抛不伪装成未配置。"""
    try:
        import database as db
        model = db.get_default_model(SSH_MODE)
        if not model:
            model = db.get_default_model(None)
        if not model:
            models = db.list_models_config()[:10]
            model = models[0] if models else None
        if not model:
            return None
        cfg_id = model.get("id")
        if cfg_id:
            fresh = db.get_model_config(cfg_id, mask_key=False)
            if not fresh:
                raise RuntimeError(f"模型配置按 id 读取失败: {cfg_id}")
            return fresh
        return model
    except Exception as e:
        logger.warning("获取模型配置失败: %s", e)
        raise


def _evidence_line(tool_name: str, ok: bool, text: str) -> str:
    rc = None
    if text and has_exit_sentinel(text):
        try:
            _out, _err, rc = remote_parts(text)
        except Exception:
            rc = None
    rc_part = f" rc={rc}" if rc is not None else f" success={ok}"
    snippet = (text or "").strip().replace("\n", " ")[:160]
    return f"{tool_name}:{rc_part} {snippet}"


async def _execute_one(
    tc: Any,
    sub_ctx: RunContext,
    messages: list[dict],
    reins: Any,
    saddle: Any,
    allowed_set: set[str],
    evidence: list[str],
    target_host: str = "",
) -> str:
    entry: dict[str, Any] = {
        "tool": tc.name, "args": tc.args, "iteration": sub_ctx.iteration, "success": None,
    }
    sub_ctx.tool_calls_log.append(entry)
    sub_ctx.current_tool_call = entry

    pre = await reins.check(ReinPoint.PRE_TOOL_CALL, sub_ctx)
    if pre.events:
        for ev in pre.events:
            logger.info("[Worker] PRE 事件(子任务无独立审批通道，丢弃): %s", getattr(ev, "kind", "?"))
    if pre.inject_messages:
        messages.extend(pre.inject_messages)
    if pre.intercepted:
        entry["success"] = False
        evidence.append(_evidence_line(tc.name, False, str(pre.intercept_reason or ""))[:220])
        return f"工具调用被拦截: {pre.intercept_reason}"

    # 白名单在 PRE 之后、执行之前的最后一道闸（即使拦截器链被裁剪也不放行）
    if tc.name not in allowed_set:
        entry["success"] = False
        evidence.append(_evidence_line(tc.name, False, "白名单外工具已拒绝"))
        return f"[子 Agent 拒绝] 工具 {tc.name} 不在本任务允许的工具白名单内。"

    req_host = str((tc.args or {}).get("target_host") or "").strip()
    if target_host and req_host and req_host != target_host:
        entry["success"] = False
        return f"[子 Agent 拒绝] 工具请求目标主机 {req_host} 与本 Worker 限定主机 {target_host} 不符。"

    result, _undo = await saddle.execute(tc, sub_ctx, auto_rollback=False)
    entry["success"] = result.success
    try:
        await reins.check(ReinPoint.POST_TOOL_CALL, sub_ctx)
    except Exception as e:  # 审计链异常不吞掉工具结果，但必须留痕
        logger.warning("[Worker] POST_TOOL_CALL 检查失败: %s", e)
    finally:
        sub_ctx.current_tool_call = None

    if getattr(result, "pending_delivery", None):
        entry["success"] = False
        msg = "工具调用被拦截: 子 Agent 不允许交付可见终端（无该通道）"
        evidence.append(_evidence_line(tc.name, False, msg))
        return msg
    if result.success:
        out = result.output or "(空输出)"
        evidence.append(_evidence_line(tc.name, True, out))
        return out
    text = f"工具执行失败: {result.error or '未知错误'}"
    if result.output:
        text += f"\n--- 部分输出（末尾 2000 字）---\n{result.output[-2000:]}"
    evidence.append(_evidence_line(tc.name, False, text))
    return text


async def _summarize(
    llm: Any, model_id: str, system_prompt: str, task: str,
    observations: list[str], tool_ctx: Any, max_tokens: int,
) -> tuple[str, int, int]:
    """返回 (结论正文, prompt_tokens, completion_tokens)；同时上报主 CostTracker。"""
    if not observations:
        raise RuntimeError("[子 Agent 未取得任何观测即到达迭代上限]")
    summary_system = (
        f"{system_prompt}\n\n"
        "（侦察迭代数已达上限，停止继续观测。基于下方已收集的观测给出结论，"
        "并明确列出哪些方面尚未验证、建议主 Agent 如何补查。）"
    )
    obs_block = "\n\n".join(observations[-12:])
    try:
        result = await asyncio.wait_for(
            llm.call(
                messages=[
                    {"role": "system", "content": summary_system},
                    {"role": "user", "content": f"{task}\n\n--- 已收集的观测 ---\n{obs_block}"},
                ],
                tools=[], model=model_id, temperature=0.5,
                max_tokens=max_tokens, enable_thinking=False,
            ),
            timeout=DEFAULT_LLM_TIMEOUT,
        )
    except asyncio.TimeoutError:
        raise RuntimeError("[子 Agent 收尾总结调用超时]")
    except Exception as e:
        raise RuntimeError(f"[子 Agent 收尾总结调用失败: {e}]") from e
    record_tokens(tool_ctx, result)
    text = (result.content or "").strip()
    if not text:
        raise RuntimeError("[子 Agent 收尾总结返回空内容]")
    return text, int(getattr(result, "prompt_tokens", 0) or 0), int(getattr(result, "completion_tokens", 0) or 0)


async def run_governed_loop(
    *,
    goal: str,
    system_prompt: str,
    extra_context: str = "",
    allowed_tools: Iterable[str] = tuple(sorted(READONLY_TOOLS)),
    tool_ctx: Any = None,
    reins: Any,
    saddle: Any,
    model_cfg: dict[str, Any] | None = None,
    llm: Any = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    timeout_s: float = DEFAULT_TOTAL_BUDGET,
    llm_timeout: float = DEFAULT_LLM_TIMEOUT,
    max_tokens_per_turn: int = MAX_WORKER_TOKENS_PER_TURN,
    task_id: str = "",
    kind: str = "recon",
    target_host: str = "",
    ssh_session_id: str = "",
    budget_tokens: int = 0,
    budget_guard: Optional[Callable[[int, int], bool]] = None,
) -> WorkerArtifact:
    """执行一个受限 Worker ReAct 循环；所有普通失败都返回非 completed 的 Artifact。"""
    allowed = tuple(dict.fromkeys(str(t) for t in allowed_tools if str(t)))
    allowed_set = set(allowed)
    timeout_s = max(0.5, float(timeout_s))
    usage = {"pt": 0, "ct": 0}
    evidence: list[str] = []
    observations: list[str] = []

    if kind == "recon" and not allowed_set.issubset(READONLY_TOOLS):
        return WorkerArtifact(
            task_id=task_id, goal=goal, target_host=target_host, status="failed",
            error="recon 类型 Worker 的 allowed_tools 超出只读白名单 READONLY_TOOLS，拒绝启动",
        )

    try:
        inner = _run_loop_inner(
            goal=goal, system_prompt=system_prompt, extra_context=extra_context,
            allowed=allowed, allowed_set=allowed_set, tool_ctx=tool_ctx,
            reins=reins, saddle=saddle, model_cfg=model_cfg, llm=llm,
            max_iterations=max_iterations, timeout_s=timeout_s, llm_timeout=llm_timeout,
            max_tokens_per_turn=max_tokens_per_turn, kind=kind, target_host=target_host,
            ssh_session_id=ssh_session_id,
            budget_tokens=budget_tokens, budget_guard=budget_guard,
            evidence=evidence, observations=observations, usage=usage,
        )
        summary, unverified = await asyncio.wait_for(inner, timeout=timeout_s)
        return WorkerArtifact(
            task_id=task_id, goal=goal, target_host=target_host, status="completed",
            summary=truncate_summary(summary), evidence=evidence[-20:],
            unverified_items=unverified, prompt_tokens=usage["pt"], completion_tokens=usage["ct"],
        )
    except asyncio.TimeoutError:
        logger.warning("Worker 触发强制总墙钟超时 task_id=%s timeout=%.0fs", task_id, timeout_s)
        partial = "\n\n".join(observations[-4:])[:2500]
        summary_txt = f"任务超过 {timeout_s:.0f}s 墙钟上限被终止，尚未形成完整结论。"
        if partial:
            summary_txt += f"\n（部分观测摘要，仅供参考：\n{partial}）"
        return WorkerArtifact(
            task_id=task_id, goal=goal, target_host=target_host, status="timeout",
            summary=summary_txt, evidence=evidence[-20:],
            unverified_items=["整体任务在墙钟预算耗尽时仍未完成，上述片段未经最终核验"],
            prompt_tokens=usage["pt"], completion_tokens=usage["ct"],
            error=f"[子 Agent 整体超时 {timeout_s:.0f}s]",
        )
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning("Worker 执行失败 task_id=%s: %s", task_id, e)
        return WorkerArtifact(
            task_id=task_id, goal=goal, target_host=target_host, status="failed",
            summary="", evidence=evidence[-20:], error=str(e),
            unverified_items=["Worker 未正常完成，未验证内容请另行补查"],
            prompt_tokens=usage["pt"], completion_tokens=usage["ct"],
        )


async def _run_loop_inner(
    *, goal: str, system_prompt: str, extra_context: str,
    allowed: tuple[str, ...], allowed_set: set[str], tool_ctx: Any,
    reins: Any, saddle: Any, model_cfg: dict[str, Any] | None, llm: Any,
    max_iterations: int, timeout_s: float, llm_timeout: float, max_tokens_per_turn: int,
    kind: str, target_host: str, budget_tokens: int,
    budget_guard: Optional[Callable[[int, int], bool]],
    evidence: list[str], observations: list[str], usage: dict[str, int],
    ssh_session_id: str = "",
) -> tuple[str, list[str]]:
    from agent.harness.llm_client import StreamLLMClient

    if not model_cfg:
        model_cfg = await asyncio.to_thread(resolve_subagent_model_config)
    if not model_cfg:
        raise RuntimeError("[子 Agent] 未找到可用模型配置，无法运行")
    model_id = model_cfg.get("model_id") or model_cfg.get("id", "")
    if llm is None:
        llm = StreamLLMClient(base_url=model_cfg["base_url"], api_key=model_cfg["api_key"])

    schemas = [
        s for s in (saddle.schemas() if hasattr(saddle, "schemas") else [])
        if (s.get("function") or {}).get("name") in allowed_set
    ]
    eff_prompt = system_prompt.strip() or "你是受限侦察专家，只基于只读观测给出可核验结论。"
    sub_ctx = RunContext.new(
        task=goal,
        conversation_id=getattr(tool_ctx, "conversation_id", "") or "",
        ssh_session_id=ssh_session_id or getattr(tool_ctx, "ssh_session_id", "") or "",
        environment=getattr(tool_ctx, "environment", "test") or "test",
        visible_terminal=False,
        system_prompt=eff_prompt,
        history=[],
        memories=[],
        config=AgentConfig(max_iterations=max_iterations + 1),
    )
    sub_ctx.metadata["saddle"] = saddle
    gov = getattr(tool_ctx, "governance", None) if tool_ctx is not None else None
    run_meta = getattr(gov, "run_metadata", None) if gov is not None else None
    if isinstance(run_meta, dict):
        # 继承计划模式与目标主机限域：PlanModeGuard / 主机限域 Reins 在 Worker 内部同样生效
        if run_meta.get("permission_mode"):
            sub_ctx.metadata["permission_mode"] = run_meta["permission_mode"]
        if not target_host and run_meta.get("target_host"):
            target_host = str(run_meta["target_host"])
    if target_host:
        sub_ctx.metadata["target_host"] = target_host

    messages: list[dict] = [
        {"role": "system", "content": worker_system_prompt(eff_prompt, bool(schemas), kind)},
    ]
    user_content = goal + (f"\n\n--- 附加上下文 ---\n{extra_context}" if extra_context else "")
    messages.append({"role": "user", "content": user_content})

    started = time.monotonic()
    pt_acc = 0
    ct_acc = 0
    final_text = ""
    unverified: list[str] = []
    budget_stopped = False

    budget_margin = min(5.0, timeout_s / 4.0)
    for iteration in range(max_iterations):
        remaining = timeout_s - (time.monotonic() - started)
        if remaining <= budget_margin:
            logger.warning("Worker 接近整体墙钟预算（剩余 %.1fs），提前进入收尾", remaining)
            unverified.append("接近墙钟预算上限提前收尾")
            break
        sub_ctx.iteration = iteration
        sub_ctx.metadata["iteration"] = iteration
        try:
            llm_out = await asyncio.wait_for(
                llm.call(
                    messages=messages, tools=schemas, model=model_id, temperature=0.5,
                    max_tokens=max_tokens_per_turn, enable_thinking=False,
                ),
                timeout=max(1.0, min(llm_timeout, remaining)),
            )
        except asyncio.TimeoutError:
            raise RuntimeError("[子 Agent LLM 调用超时]")
        except Exception as e:
            raise RuntimeError(f"[子 Agent LLM 调用失败: {e}]") from e

        call_pt = int(getattr(llm_out, "prompt_tokens", 0) or 0)
        call_ct = int(getattr(llm_out, "completion_tokens", 0) or 0)
        pt_acc += call_pt
        ct_acc += call_ct
        usage["pt"], usage["ct"] = pt_acc, ct_acc
        record_tokens(tool_ctx, llm_out)
        # 预算账本按增量累加；返回 False 表示已触顶，停止新观测进入收尾
        if budget_guard is not None and not budget_guard(call_pt, call_ct):
            unverified.append("共享 token 预算已耗尽，基于现有观测提前收尾")
            budget_stopped = True
            break

        if not llm_out.tool_calls:
            final_text = (llm_out.content or "").strip()
            if not final_text and not observations:
                raise RuntimeError("[子 Agent 返回空内容]")
            break

        messages.append({
            "role": "assistant",
            "content": llm_out.content or "",
            "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.name, "arguments": _args_to_json(tc.args)}}
                for tc in llm_out.tool_calls
            ],
        })
        for tc in llm_out.tool_calls:
            result_text = await _execute_one(
                tc, sub_ctx, messages, reins, saddle, allowed_set, evidence, target_host)
            observations.append(f"[{tc.name}] {result_text}")
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": result_text})

        if budget_tokens > 0 and (pt_acc + ct_acc) >= budget_tokens:
            unverified.append(f"Worker 自身 token 预算 {budget_tokens} 已达上限")
            final_text = ""
            break

    if not final_text:
        if budget_stopped:
            # 触顶后不再额外调一次 LLM 总结（否则账本上限之后还会再花一笔）；
            # 直接基于已有观测给出可读的降级摘要，并保留「未完整核验」标记。
            partial = "\n\n".join(observations[-4:])[:2500]
            final_text = "共享 token 预算已耗尽，基于现有观测提前收尾，尚未形成完整结论。"
            if partial:
                final_text += f"\n（部分观测摘要，仅供参考：\n{partial}）"
        else:
            summary_text, s_pt, s_ct = await _summarize(
                llm, model_id, eff_prompt, goal, observations, tool_ctx, max_tokens_per_turn)
            pt_acc += s_pt
            ct_acc += s_ct
            usage["pt"], usage["ct"] = pt_acc, ct_acc
            final_text = summary_text
    return final_text, unverified
