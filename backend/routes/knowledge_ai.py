"""知识库段落级 AI 续写路由：一段原文 → 一段续写草稿（纯推理，无工具）。

与 routes/agent_commit.py 同一管线与护栏：tools=[] + enable_thinking=False ——
本端点不可能执行任何操作，只是文字续写。草稿由前端编辑器插到段落下方，
用户改完随自动保存走正常入库切片，本端点不落库、不投 job。
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import database as db
from knowledge import roles, store
from prompts import SSH_MODE
from routes.terminal import _get_model_config

logger = logging.getLogger(__name__)
router = APIRouter()

_MAX_DRAFT_CHARS = 400


class ContinueRequest(BaseModel):
    """POST /knowledge/docs/{doc_id}/continue —— 续写的最小上下文。

    text 是被续写段的纯文本（前端块模型剥掉语法记号后给出）；heading 是
    最近一级标题（可选），帮模型定位这页笔记在讲什么。"""
    text: str = Field(..., min_length=1, max_length=4000)
    heading: str = Field("", max_length=200)


def _sanitize_draft(text: str) -> str:
    """LLM 输出 → 可直接插入的草稿：剥围栏与引号壳、压平为单段、截断。"""
    s = (text or "").strip()
    if s.startswith("```"):
        lines = s.split("\n")
        # 剥掉首行的围栏记号（```lang），但保留同行剩余内容 —— 模型偶尔会把
        # 正文直接写在围栏行上，整行丢弃会吞字
        first = lines[0][3:].strip()
        lines = ([first] if first else []) + lines[1:]
        while lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines)
    # 续写是要落进笔记的散文，不保留 markdown 结构记号
    s = s.replace("#", "").replace("*", "").replace(">", "")
    s = " ".join(part.strip() for part in s.split("\n") if part.strip())
    return s[:_MAX_DRAFT_CHARS].rstrip()


def _role_style_hint(role_id: str | None) -> str:
    if not role_id:
        return ""
    try:
        role = roles.get_role(role_id)
    except Exception as e:  # 角色读不到只降级文风提示，不挡续写
        logger.debug("续写读取角色 %s 失败（降级为无文风提示）: %s", role_id, e)
        return ""
    if not role:
        return ""
    name = str(role.get("name") or "").strip()
    # kb_roles 没有 personality / background（那是 cKunBot 人格的列）：文风看 style 与 tone，
    # 读不存在的列只会恒为空串，等于文风提示从来没生效过。
    style = "；".join(
        str(role.get(key) or "").strip()
        for key in ("style", "tone")
    ).strip("；")
    if not name and not style:
        return ""
    hint = "文风参考："
    if name:
        hint += f"作者角色「{name}」"
    if style:
        hint += f"（{style[:200]}）"
    return hint


@router.post("/knowledge/docs/{doc_id}/continue")
async def continue_knowledge_doc(doc_id: str, req: ContinueRequest):
    """续写一段笔记（纯推理，无工具）。

    模型解析口径与 /agent/commit-message 一致：默认模型 > 第一个可用模型；
    一个都没有才要求先配置。失败返回 4xx/5xx，前端把错误留在状态行，
    不打断写作。"""
    doc = await asyncio.to_thread(store.get_document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")

    cfg = await asyncio.to_thread(db.get_default_model, SSH_MODE) or await asyncio.to_thread(db.get_default_model, None)
    effective_model_id = (cfg or {}).get("id") or (cfg or {}).get("model_id")
    if not effective_model_id:
        models = await asyncio.to_thread(db.list_models_config)
        if not models:
            raise HTTPException(
                status_code=400,
                detail="还没有可用的 AI 模型：请到 设置 → AI 模型 添加并保存，然后重试",
            )
        effective_model_id = models[0].get("id") or models[0].get("model_id")

    model_cfg = await asyncio.to_thread(_get_model_config, effective_model_id)
    if not model_cfg:
        raise HTTPException(
            status_code=404,
            detail=f"模型配置已失效（{effective_model_id}）：请到 设置 → AI 模型 检查后重试",
        )

    role_hint = await asyncio.to_thread(_role_style_hint, doc.get("author_role_id"))
    system_prompt = (
        "你是中文笔记续写助手。根据给定的这一段原文，顺着同样的语气与话题写一段承接文字："
        "30 到 120 字，输出一段连贯散文，不要标题、列表、解释、引号或代码围栏，"
        "不要重复原文已有的内容，不要以「以下是」这类引导语开头。"
    )
    if role_hint:
        system_prompt += role_hint
    heading = req.heading.strip()
    user_content = ""
    if heading:
        user_content += f"这篇笔记的小节标题：{heading}\n\n"
    user_content += f"这一段的原文：\n{req.text.strip()}"

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    from agent.harness.llm_client import StreamLLMClient

    llm = StreamLLMClient(base_url=model_cfg["base_url"], api_key=model_cfg["api_key"])
    try:
        out = await asyncio.wait_for(
            llm.call(
                messages=messages,
                tools=[],  # 空工具面 = 纯推理：本端点不可能执行任何操作
                model=model_cfg.get("model_id") or model_cfg.get("name", ""),
                temperature=0.7,
                max_tokens=300,
                enable_thinking=False,
                top_p=model_cfg.get("top_p", 0.9),
            ),
            timeout=45.0,
        )
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="模型服务 45 秒未响应：稍后重试，或先手写这一段")
    except Exception as e:
        logger.warning("笔记续写 LLM 调用失败: %s", e)
        raise HTTPException(
            status_code=502,
            detail=f"模型调用失败（{str(e)[:120] or '服务异常'}）：稍后重试，或先手写这一段",
        ) from e

    draft = _sanitize_draft(out.content)
    if not draft:
        raise HTTPException(status_code=502, detail="模型返回了空结果：可重试，或先手写这一段")
    return {"text": draft}
