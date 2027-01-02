"""轨迹反思闭环（统一 L1 规则评分 + L2 LLM 深度反思）。

L1（确定性，始终可用）：复用 agent.reflection.MetaReflection 对 TraceDigest 打分，
并把每条发现证据化（evidence_span_ids 指向真实 span）。

L2（有界 LLM，按需触发）：在失败 / 达到步数上限 / 人工差评 / 手动触发时，
把 TraceDigest 摘要交给模型，要求按 JSON 契约输出
summary / what_went_well / what_went_wrong[{root_cause, evidence_span_ids}] /
lessons / suggestions / confidence。服务端校验 evidence_span_ids 必须存在于
本次摘要的 span 集合中（不存在的丢弃并计数），所有文本清洗后入库。

产物：
- 结构化结果写入 agent_strategies（strategy_type="reflection"，config 兼容旧
  score/efficiency/... 字段供 EvolutionEngine 继续使用，并附加 trace_id /
  engine_version / findings / l2 等结构化字段）；
- L2 置信度达标时把经验沉淀进 memories（kind="postmortem"，兼容旧事后复盘记忆）；
- 历史反思经 load_reflection_injection 提供有界 [历史反思] 段注入后续 run 提示词。

降级铁律：L2 任何失败（超时/异常/解析失败/证据全无效）都 fail-open，
L1 结果照常落库，绝不向调用方抛异常。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from agent.prompt_safety import clean_memory_item

logger = logging.getLogger(__name__)

ENGINE_VERSION = "trace-reflection-v1"
# 兼容旧事后复盘记忆 kind（PostmortemRein 已并入本管线）
POSTMORTEM_MEMORY_KIND = "postmortem"

_L2_TIMEOUT_S = 20.0
_L2_MAX_TOKENS = 700
_MIN_CONFIDENCE_FOR_MEMORY = 0.5
_MIN_CONFIDENCE_FOR_INJECTION = 0.5
_MAX_LIST_ITEMS = 6
_MAX_ITEM_CHARS = 300
_MEMORY_CONTENT_LIMIT = 1200

_L2_PROMPT = (
    "你是 AI 智能体的轨迹复盘助手。下面是一次运行的轨迹摘要，请基于证据复盘。\n"
    "只输出一个 JSON 对象，不要 Markdown 代码块，不要额外解释，字段如下：\n"
    "{{\n"
    "  \"summary\": \"一句话总结这次运行的得失\",\n"
    "  \"what_went_well\": [\"做得好的地方\"],\n"
    "  \"what_went_wrong\": [{{\"root_cause\": \"问题根因\", \"evidence_span_ids\": [\"sp_xxx\"]}}],\n"
    "  \"lessons\": [\"下次可复用的经验教训\"],\n"
    "  \"suggestions\": [\"具体改进建议\"],\n"
    "  \"confidence\": 0.0 到 1.0 之间的数字\n"
    "}}\n"
    "约束：evidence_span_ids 只能从下方 [可用证据 Span] 列表中选择，没有证据时留空数组，"
    "禁止编造 id；只陈述摘要中能看到的事实。\n\n"
    "[可用证据 Span]\n{span_ids}\n\n"
    "[轨迹摘要]\n{digest}"
)

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def _parse_cfg(raw: Any) -> Optional[dict]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
        except (json.JSONDecodeError, TypeError):
            return None
    return None


def _clean(text: Any, limit: int = _MAX_ITEM_CHARS) -> str:
    cleaned = clean_memory_item(str(text or ""))
    if len(cleaned) > limit:
        return cleaned[:limit] + "…"
    return cleaned


def _clean_list(value: Any, limit: int = _MAX_LIST_ITEMS) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if not isinstance(item, (str, int, float)):
            continue
        text = _clean(item)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def should_run_l2(status: str, *, feedback: str = "", manual: bool = False) -> bool:
    """L2 触发判据：失败 / 触顶 / 人工差评 / 手动。"""
    if manual:
        return True
    if (feedback or "").strip().lower() == "bad":
        return True
    return str(status or "") in ("failed", "max_reached")


def parse_l2_output(raw: str, valid_span_ids: set[str]) -> Optional[dict]:
    """解析并校验 L2 JSON 输出；非法/空结果返回 None（fail-open）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    text = _JSON_FENCE_RE.sub("", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    summary = _clean(data.get("summary"))
    went_well = _clean_list(data.get("what_went_well"))
    lessons = _clean_list(data.get("lessons"))
    suggestions = _clean_list(data.get("suggestions"))

    went_wrong: list[dict] = []
    dropped: list[str] = []
    raw_wrong = data.get("what_went_wrong")
    if isinstance(raw_wrong, list):
        for item in raw_wrong[:_MAX_LIST_ITEMS]:
            if isinstance(item, str):
                cause = _clean(item)
                ids: list[str] = []
            elif isinstance(item, dict):
                cause = _clean(item.get("root_cause") or item.get("cause") or "")
                ids = []
                raw_ids = item.get("evidence_span_ids")
                if isinstance(raw_ids, list):
                    for sid in raw_ids[:8]:
                        sid_s = str(sid or "").strip()
                        if not sid_s:
                            continue
                        if sid_s in valid_span_ids:
                            if sid_s not in ids:
                                ids.append(sid_s)
                        elif sid_s not in dropped:
                            dropped.append(sid_s)
            else:
                continue
            if cause or ids:
                went_wrong.append({"root_cause": cause, "evidence_span_ids": ids})

    if not (summary or went_well or went_wrong or lessons or suggestions):
        return None

    confidence = 0.5
    raw_conf = data.get("confidence")
    if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool):
        confidence = max(0.0, min(1.0, float(raw_conf)))

    evidence_span_ids: list[str] = []
    for item in went_wrong:
        for sid in item["evidence_span_ids"]:
            if sid not in evidence_span_ids:
                evidence_span_ids.append(sid)

    return {
        "summary": summary,
        "what_went_well": went_well,
        "what_went_wrong": went_wrong,
        "lessons": lessons,
        "suggestions": suggestions,
        "confidence": round(confidence, 3),
        "evidence_span_ids": evidence_span_ids,
        "dropped_evidence_ids": dropped[:10],
    }


def resolve_llm_config() -> Optional[dict]:
    """解析默认模型配置（未掩码）供 L2 调用；不可用返回 None。"""
    try:
        import database as db
        from prompts import SSH_MODE

        default = (
            db.get_default_model(SSH_MODE, mask_key=False)
            or db.get_default_model(None, mask_key=False)
        )
        if not default:
            return None
        mid = default.get("id") or default.get("model_id")
        cfg = db.get_model_config(mid, mask_key=False) if mid else default
        cfg = cfg or default
        base_url = cfg.get("base_url") or default.get("base_url") or ""
        model = cfg.get("model_id") or cfg.get("id") or default.get("model_id") or ""
        if not (base_url and model):
            return None
        return {
            "base_url": base_url,
            "api_key": cfg.get("api_key") or default.get("api_key") or "",
            "model": model,
        }
    except Exception as e:
        logger.warning("解析轨迹反思模型配置失败: %s", e)
        return None


def _llm_config_from_model_cfg(model_cfg: Optional[dict]) -> Optional[dict]:
    if not isinstance(model_cfg, dict):
        return None
    base_url = model_cfg.get("base_url") or ""
    model = model_cfg.get("model_id") or model_cfg.get("id") or model_cfg.get("model") or ""
    if not (base_url and model):
        return None
    return {
        "base_url": base_url,
        "api_key": model_cfg.get("api_key") or "",
        "model": model,
    }


async def _call_l2_llm(llm_config: dict, prompt: str) -> str:
    from agent.harness.llm_client import StreamLLMClient

    client = StreamLLMClient(
        base_url=llm_config["base_url"], api_key=llm_config.get("api_key") or "",
    )
    out = await asyncio.wait_for(
        client.call(
            messages=[{"role": "user", "content": prompt}],
            tools=[],
            model=llm_config["model"],
            temperature=0.2,
            max_tokens=_L2_MAX_TOKENS,
            enable_thinking=False,
        ),
        timeout=_L2_TIMEOUT_S,
    )
    return str(getattr(out, "content", "") or "")


def _run_trace_from_digest(digest, state_history: Optional[list[dict]]):
    from agent.reflection import RunTrace

    tool_calls: list[dict] = []
    for s in digest.key_spans:
        if s.span_type != "tool":
            continue
        tool_calls.append({
            "tool": s.name or "tool",
            "success": s.status == "success",
            "result": s.output_preview or s.error,
            "iteration": s.iteration,
        })
    state_map = {
        "success": "completed", "failed": "failed", "max_reached": "max_reached",
        "human_help": "human_help", "cancelled": "cancelled",
    }
    spans_payload = [
        {
            "span_id": s.span_id, "span_type": s.span_type, "name": s.name,
            "status": s.status, "seq": idx + 1, "start_ms": 0,
            "input": s.input_preview, "output": s.output_preview, "error": s.error,
        }
        for idx, s in enumerate(digest.key_spans)
    ]
    return RunTrace(
        run_id=digest.trace_id,
        task=digest.goal,
        mode="ssh",
        final_state=state_map.get(digest.status, digest.status or "completed"),
        iterations=digest.iterations,
        tool_calls=tool_calls,
        cost_usd=digest.cost_usd,
        total_tokens=digest.tokens_in + digest.tokens_out,
        state_history=list(state_history or []),
        spans=spans_payload,
    )


def _loop_finding(digest) -> Optional[dict]:
    alert = digest.loop_alert
    if not isinstance(alert, dict):
        return None
    valid = set(digest.evidence_span_ids)
    ids = [str(x) for x in (alert.get("span_ids") or []) if str(x) in valid][:8]
    return {
        "code": "tool_loop",
        "severity": "error",
        "message": _clean(alert.get("text") or "疑似工具循环", 200),
        "evidence_span_ids": ids,
    }


def _write_lesson_memory(digest, l2: dict) -> bool:
    """把 L2 经验沉淀为 memories（kind=postmortem 兼容）；同 run 不重复写。"""
    try:
        confidence = float(l2.get("confidence") or 0.0)
        lessons = l2.get("lessons") or []
        suggestions = l2.get("suggestions") or []
        summary = str(l2.get("summary") or "")
        if confidence < _MIN_CONFIDENCE_FOR_MEMORY:
            return False
        if not (lessons or suggestions or summary):
            return False
        from agent.memory import mstore

        existing = mstore.list_memories(kind=POSTMORTEM_MEMORY_KIND, limit=200)
        if any(str(row.get("agent_run_id") or "") == digest.trace_id for row in existing):
            return False
        parts: list[str] = []
        if summary:
            parts.append(f"摘要：{summary}")
        if lessons:
            parts.append("经验：" + "；".join(lessons))
        if suggestions:
            parts.append("建议：" + "；".join(suggestions))
        content = _clean(" ".join(parts), _MEMORY_CONTENT_LIMIT)
        title = _clean(f"复盘：{digest.goal[:50]}", 80)
        mstore.add_memory(
            kind=POSTMORTEM_MEMORY_KIND,
            content=content,
            scope="global",
            title=title,
            source="agent",
            importance=round(0.4 + 0.4 * confidence, 3),
            agent_run_id=digest.trace_id,
        )
        return True
    except Exception as e:
        logger.warning("轨迹反思经验入库失败（跳过）: %s", e)
        return False


async def reflect_trace(
    trace_id: str,
    *,
    manual: bool = False,
    feedback: str = "",
    mode: str = "ssh",
    llm_config: Optional[dict] = None,
    model_cfg: Optional[dict] = None,
    config: Any = None,
    digest: Any = None,
    fallback: Optional[dict] = None,
    state_history: Optional[list[dict]] = None,
    write_memory: bool = True,
) -> Optional[dict]:
    """统一轨迹反思入口：L1 必跑，L2 按条件触发，结果落库并返回结构化 dict。"""
    from agent.reflection import MetaReflection
    from agent.trace_digest import build_trace_digest, build_trace_digest_from_run

    if digest is None:
        try:
            digest = await asyncio.to_thread(build_trace_digest, trace_id)
        except Exception as e:
            logger.debug("读取轨迹摘要失败（走 fallback）: %s", e)
            digest = None
        if digest is None or (not digest.span_ids and fallback):
            if fallback:
                try:
                    digest = build_trace_digest_from_run(
                        run_id=trace_id,
                        task=str(fallback.get("task") or ""),
                        final_state=str(fallback.get("final_state") or "completed"),
                        iterations=int(fallback.get("iterations") or 0),
                        tool_calls=fallback.get("tool_calls") or [],
                        final_content=str(fallback.get("final_content") or ""),
                        cost_usd=float(fallback.get("cost_usd") or 0.0),
                        total_tokens=int(fallback.get("total_tokens") or 0),
                        errors=list(fallback.get("errors") or []),
                    )
                except Exception as e:
                    logger.warning("构建轨迹兜底摘要失败: %s", e)
                    return None
        if digest is None:
            return None

    state_hist = state_history
    if state_hist is None and isinstance(fallback, dict):
        state_hist = fallback.get("state_history") or []
    run_trace = _run_trace_from_digest(digest, state_hist)
    reflection_mgr = MetaReflection()
    l1 = await asyncio.to_thread(reflection_mgr.reflect, run_trace)
    findings = list(l1.findings)
    loop = _loop_finding(digest)
    if loop is not None:
        findings.insert(0, loop)

    # ── L2 触发与调用（fail-open）──
    enabled = True
    if config is not None:
        enabled = bool(getattr(config, "trace_reflection_enabled", True))
    l2: Optional[dict] = None
    skipped_reason = ""
    cfg = llm_config or _llm_config_from_model_cfg(model_cfg)
    if not should_run_l2(digest.status, feedback=feedback, manual=manual):
        skipped_reason = "not_triggered"
    elif not enabled:
        skipped_reason = "disabled"
    else:
        if cfg is None:
            cfg = await asyncio.to_thread(resolve_llm_config)
        if cfg is None:
            skipped_reason = "no_llm_config"
        else:
            prompt = _L2_PROMPT.format(
                span_ids=", ".join(digest.evidence_span_ids[:80]) or "（无）",
                digest=digest.to_text(),
            )
            try:
                raw = await _call_l2_llm(cfg, prompt)
                parsed = parse_l2_output(raw, set(digest.evidence_span_ids))
                if parsed is None:
                    skipped_reason = "invalid_output"
                    logger.info("轨迹反思 L2 输出无效，跳过 (trace=%s)", trace_id)
                else:
                    l2 = parsed
                    l2["model"] = cfg.get("model") or ""
            except Exception as e:
                skipped_reason = "llm_error"
                logger.warning("轨迹反思 L2 调用失败（fail-open）: %s", e)

    memory_written = False
    if l2 is not None and write_memory:
        memory_written = await asyncio.to_thread(_write_lesson_memory, digest, l2)

    reflected_at = datetime.now(timezone.utc).isoformat()
    evidence_span_ids = list(digest.evidence_span_ids)
    extra_config = {
        "trace_id": digest.trace_id,
        "run_id": digest.trace_id,
        "engine_version": ENGINE_VERSION,
        "status": digest.status,
        "model": (l2 or {}).get("model") or digest.model or "",
        "l2": l2,
        "l2_skipped_reason": skipped_reason,
        "feedback": feedback or "",
        "memory_written": memory_written,
        "evidence_span_ids": evidence_span_ids[:80],
    }
    reflection_id = ""
    try:
        reflection_id = await asyncio.to_thread(
            reflection_mgr.save_reflection,
            l1, mode=mode, task=digest.goal,
            cost_usd=digest.cost_usd, iterations=digest.iterations,
            total_tokens=digest.tokens_in + digest.tokens_out,
            trace_id=digest.trace_id, findings=findings, extra_config=extra_config,
        ) or ""
    except Exception as e:
        logger.warning("保存轨迹反思失败: %s", e)

    logger.info(
        "轨迹反思完成 (trace=%s, score=%.2f, l2=%s, memory=%s)",
        trace_id, l1.score, "yes" if l2 else skipped_reason or "no", memory_written,
    )
    return {
        "reflection_id": reflection_id,
        "trace_id": digest.trace_id,
        "run_id": digest.trace_id,
        "created_at": "",
        "reflected_at": reflected_at,
        "engine_version": ENGINE_VERSION,
        "status": digest.status,
        "score": l1.score,
        "l1": {
            "score": l1.score,
            "efficiency": l1.efficiency,
            "robustness": l1.robustness,
            "safety": l1.safety,
            "completion": l1.completion,
            "cost": l1.cost,
            "insights": l1.insights,
            "suggestions": l1.suggestions,
            "summary": l1.summary,
            "findings": findings,
        },
        "l2": l2,
        "l2_skipped_reason": skipped_reason,
        "model": extra_config["model"],
        "feedback": feedback or "",
        "memory_written": memory_written,
        "evidence_span_ids": evidence_span_ids[:80],
    }


def get_trace_reflection(trace_id: str) -> Optional[dict]:
    """读取某条轨迹最新的结构化反思；没有返回 None。"""
    if not trace_id:
        return None
    try:
        import database as db

        rows = db.get_agent_strategies(strategy_type="reflection", limit=300)
    except Exception as e:
        logger.warning("读取轨迹反思失败: %s", e)
        return None
    matches: list[tuple[str, dict, dict]] = []
    for row in rows:
        cfg = _parse_cfg(row.get("config"))
        if not cfg:
            continue
        tid = str(cfg.get("trace_id") or cfg.get("run_id") or "")
        if tid != trace_id:
            continue
        matches.append((str(cfg.get("reflected_at") or row.get("created_at") or ""), row, cfg))
    if not matches:
        return None
    matches.sort(key=lambda x: x[0], reverse=True)
    _, row, cfg = matches[0]
    return {
        "reflection_id": row.get("id", ""),
        "trace_id": trace_id,
        "run_id": cfg.get("run_id") or trace_id,
        "created_at": row.get("created_at") or "",
        "reflected_at": cfg.get("reflected_at") or "",
        "engine_version": cfg.get("engine_version") or "l1-rules",
        "status": cfg.get("status") or "",
        "score": cfg.get("score"),
        "l1": {
            "score": cfg.get("score"),
            "efficiency": cfg.get("efficiency"),
            "robustness": cfg.get("robustness"),
            "safety": cfg.get("safety"),
            "completion": cfg.get("completion"),
            "cost": cfg.get("cost"),
            "insights": cfg.get("insights") or [],
            "suggestions": cfg.get("suggestions") or [],
            "summary": row.get("content") or "",
            "findings": cfg.get("findings") or [],
        },
        "l2": cfg.get("l2"),
        "l2_skipped_reason": cfg.get("l2_skipped_reason") or "",
        "model": cfg.get("model") or "",
        "feedback": cfg.get("feedback") or "",
        "memory_written": bool(cfg.get("memory_written")),
        "evidence_span_ids": cfg.get("evidence_span_ids") or [],
    }


def load_reflection_injection(limit: int = 3, max_chars: int = 600) -> str:
    """构造注入 system prompt 的历史反思要点（有界、清洗、无内容返回空串）。"""
    try:
        import database as db

        rows = db.get_agent_strategies(strategy_type="reflection", limit=40)
    except Exception as e:
        logger.warning("加载历史反思注入失败（跳过）: %s", e)
        return ""
    lines: list[str] = []
    for row in rows:
        if not row.get("enabled", 1):
            continue
        cfg = _parse_cfg(row.get("config"))
        if not cfg:
            continue
        l2 = cfg.get("l2") if isinstance(cfg.get("l2"), dict) else None
        parts: list[str] = []
        if l2:
            try:
                conf = float(l2.get("confidence") or 0.0)
            except (TypeError, ValueError):
                conf = 0.0
            if conf < _MIN_CONFIDENCE_FOR_INJECTION:
                continue
            lessons = [str(x) for x in (l2.get("lessons") or []) if str(x).strip()][:2]
            if lessons:
                parts.append("经验：" + "；".join(_clean(x, 160) for x in lessons))
            summary = str(l2.get("summary") or "").strip()
            if summary:
                parts.append("摘要：" + _clean(summary, 160))
        else:
            suggestions = cfg.get("suggestions") or []
            insights = cfg.get("insights") or []
            if isinstance(suggestions, list) and suggestions:
                parts.append("建议：" + _clean(suggestions[0], 160))
            elif isinstance(insights, list) and insights:
                parts.append("观察：" + _clean(insights[0], 160))
        if not parts:
            continue
        line = "- " + "；".join(parts)
        if line not in lines:
            lines.append(line)
        if len(lines) >= limit:
            break
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars - 1] + "…"
    return text


_BACKGROUND_TASKS: set = set()


async def _background_reflect(run_id: str, **kwargs) -> None:
    try:
        await asyncio.wait_for(reflect_trace(run_id, **kwargs), timeout=90.0)
    except Exception as e:
        logger.warning("后台轨迹反思失败 (run=%s): %s", run_id, e)


def schedule_reflection_for_run(run_id: str, **kwargs) -> None:
    """后台触发轨迹反思（强引用持有任务，异常不向调用方抛出）。"""
    if not run_id:
        return
    try:
        task = asyncio.create_task(_background_reflect(run_id, **kwargs))
    except RuntimeError:
        # 无运行中事件循环（同步上下文调用）：跳过后台反思
        logger.debug("无事件循环，跳过后台轨迹反思 (run=%s)", run_id)
        return
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


__all__ = [
    "ENGINE_VERSION",
    "POSTMORTEM_MEMORY_KIND",
    "get_trace_reflection",
    "load_reflection_injection",
    "parse_l2_output",
    "reflect_trace",
    "resolve_llm_config",
    "schedule_reflection_for_run",
    "should_run_l2",
]
