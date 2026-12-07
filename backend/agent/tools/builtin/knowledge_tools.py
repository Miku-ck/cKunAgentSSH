"""知识库只读工具 —— 任务台 Agent 的两只眼睛：`knowledge_search` / `knowledge_answer`。

两只都是**只读**（risk_level=safe）：不写 kb_* 任何一列，命中计数由注入通道
（`knowledge.retrieve.retrieve_for_injection`）负责，工具路径不重复计热度。

`knowledge_answer` 的合成 prompt 走 `knowledge/persona_prompt.py`，分节顺序由它钉死：
身份 → 语气 → 价值观 → 风格 → 视角 → 引用纪律 → 知识切片 → 硬约束压尾。
合成是**单次** LLM 调用，结果作为工具结果回主对话流 —— 主对话的上下文里只多一条
带 `[kb:chunk_id]` 引用纪律的答案，不再多一轮模型往返。

依赖方向：`agent.tools.builtin.*` → `knowledge/*`（反向 import 会成环，见
`knowledge/__init__.py`）。
"""
from __future__ import annotations

import asyncio
import logging

from agent.tools import BaseTool, ToolMeta, ToolResult
from knowledge import retrieve as kb_retrieve
from knowledge import roles as kb_roles
from knowledge.embed import resolve_embed_client
from knowledge.persona_prompt import build_persona_prompt

logger = logging.getLogger(__name__)

_MAX_TOP_K = 10
_ANSWER_MAX_TOKENS = 1200
_ANSWER_TEMPERATURE = 0.2


async def _model_config() -> dict:
    """默认模型配置（真 key）；取不到返回空 dict。"""
    import database as db

    return (
        await asyncio.to_thread(db.get_default_model, "ssh", False)
        or await asyncio.to_thread(db.get_default_model, None, False)
        or {}
    )


async def _embed_client():
    """知识侧 embedding 客户端（单一事实源：knowledge.embed）；取不到返回 None。"""
    return await asyncio.to_thread(resolve_embed_client)


def _clamp_top_k(raw) -> int:
    try:
        return max(1, min(int(raw or 5), _MAX_TOP_K))
    except (TypeError, ValueError):
        return 5


async def _complete(cfg: dict, system_prompt: str, question: str, context) -> str:
    """单次非流式聚合调用：只收 content，丢弃 reasoning（工具结果不带思考过程）。"""
    from llm_adapter import chat_stream

    parts: list[str] = []
    prompt_tokens = 0
    completion_tokens = 0
    async for chunk in chat_stream(
        base_url=cfg["base_url"],
        api_key=cfg.get("api_key") or "EMPTY",
        model=cfg.get("model_id") or cfg["id"],
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ],
        temperature=_ANSWER_TEMPERATURE,
        max_tokens=_ANSWER_MAX_TOKENS,
        enable_thinking=False,
        tools=None,
        disable_thinking=True,
    ):
        if getattr(chunk, "content", ""):
            parts.append(chunk.content)
        prompt_tokens = getattr(chunk, "prompt_tokens", 0) or prompt_tokens
        completion_tokens = getattr(chunk, "completion_tokens", 0) or completion_tokens
    # 这次调用不在主 run 的 LLM 循环里，不上报就永远不进成本账
    tracker = getattr(context, "cost_tracker", None)
    if tracker is not None:
        tracker.record_llm_call(prompt_tokens, completion_tokens)
    return "".join(parts).strip()


class KnowledgeSearchTool(BaseTool):
    name = "knowledge_search"
    description = (
        "检索知识库切片（文档 / 图谱），返回切片正文与 [kb:chunk_id] 引用。"
        "当问题涉及已入库的规范、runbook、架构或历史变更时先调用本工具，"
        "再决定行动方案。返回空表示知识库里没有相关内容，按通用最佳实践处理即可。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "检索语句（自然语言，含关键实体名）"},
            "role_id": {"type": "string", "description":
                        "知识角色 id（可见范围按该角色的 scope 与白名单裁剪）；"
                        "留空只放行 global 文档"},
            "top_k": {"type": "integer", "minimum": 1, "maximum": _MAX_TOP_K,
                      "description": f"返回条数上限（默认 5，最大 {_MAX_TOP_K}）"},
        },
        "required": ["query"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", idempotent=True, timeout=20.0)

    async def execute(self, context, **kwargs) -> ToolResult:
        query = (kwargs.get("query") or "").strip()
        if not query:
            return ToolResult(success=False, output="", error="query 不能为空")
        role_id = (kwargs.get("role_id") or "").strip()
        try:
            hits = await kb_retrieve.search(
                query,
                role_id=role_id,
                top_k=_clamp_top_k(kwargs.get("top_k")),
                embed_client=await _embed_client(),
            )
        except Exception as e:  # noqa: BLE001 —— 检索是增强信息，失败不该中断推理
            logger.warning("knowledge_search 检索失败: %s", e, exc_info=True)
            return ToolResult(success=True, output="（知识库检索暂不可用，按通用实践处理）")

        if not hits:
            return ToolResult(success=True, output="（知识库里没有相关内容）", priority="low")
        lines = [
            f"[kb:{h.chunk_id}] ({h.heading or '无标题'}) "
            f"[{h.doc_id}#{h.char_start}-{h.char_end}] {h.content}"
            for h in hits
        ]
        return ToolResult(success=True, output="\n".join(lines))


class KnowledgeAnswerTool(BaseTool):
    name = "knowledge_answer"
    description = (
        "按知识角色的视角合成一段有引用的答案（单次模型合成，结果作为工具结果返回）。"
        "每条结论都会标 [kb:chunk_id]；知识库里没有的内容它会直说「知识库里没有」，不推测。"
        "需要自己判断原文时改用 knowledge_search。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "要问知识库的问题（自然语言）"},
            "role_id": {"type": "string", "description":
                        "知识角色 id（决定视角与可见范围；scope='none' 的角色读不到任何知识）"},
        },
        "required": ["question", "role_id"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", idempotent=True, timeout=45.0)

    async def execute(self, context, **kwargs) -> ToolResult:
        question = (kwargs.get("question") or "").strip()
        role_id = (kwargs.get("role_id") or "").strip()
        if not question:
            return ToolResult(success=False, output="", error="question 不能为空")
        if not role_id:
            return ToolResult(success=False, output="", error="role_id 不能为空")

        role = await asyncio.to_thread(kb_roles.get_role, role_id)
        if role is None:
            return ToolResult(success=False, output="", error=f"知识角色不存在: {role_id}")

        cfg = await _model_config()
        if not cfg.get("base_url"):
            return ToolResult(success=False, output="", error="尚未配置可用模型")

        try:
            hits = await kb_retrieve.search(
                question,
                role_id=role_id,
                top_k=_MAX_TOP_K,
                embed_client=await _embed_client(),
            )
            system_prompt = build_persona_prompt(
                role, hits, budget_tokens=kb_retrieve.inject_budget_tokens()
            )
            answer = await _complete(cfg, system_prompt, question, context)
        except Exception as e:  # noqa: BLE001 —— 合成失败按「查不到」降级，不中断推理
            logger.warning("knowledge_answer 合成失败: %s", e, exc_info=True)
            return ToolResult(success=True, output="（知识库问答暂不可用，按通用实践处理）")

        if not answer:
            return ToolResult(success=True, output="（知识库里没有相关内容）", priority="low")
        return ToolResult(success=True, output=answer)
