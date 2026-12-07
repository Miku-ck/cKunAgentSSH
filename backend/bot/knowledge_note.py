"""cKunBot 侧的知识注入 —— 只产出一条独立的 `[知识]` system 消息。

**不做二次 LLM 合成**：`bot/state.py` 的根基是「0 次额外模型调用」，知识注入只是把
检索到的切片原样递给模型，引用纪律由模型自己在主回复里遵守；在这里再调一次模型合成
等于给每一轮陪聊白加一次往返。

人格开关是 `bot_personas.knowledge_enabled`，读**实时人格行**而不是会话快照 ——
存量会话的 `persona_snapshot` 是建会话时落的 JSON，补列之后不会回填，快照里永远没有
这一列。

`knowledge_scope='none'` 是显式「不读知识」，这里 fail-closed 直接返回空串，绝不用
`or` 回落成 'all'（同 `knowledge/acl.py` 纪律二）。
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3

import database as db
from knowledge import acl as kb_acl
from knowledge import retrieve as kb_retrieve

logger = logging.getLogger(__name__)

_READABLE_SCOPES = frozenset({kb_acl.SCOPE_ALL, kb_acl.SCOPE_WHITELIST})
_DEFAULT_TIMEOUT_S = 1.5


def _timeout_s() -> float:
    """知识召回超时（首字前不能干等）；脏值/越界回默认。键与记忆侧分开存。"""
    raw = db.get_app_setting("bot.knowledge_search_timeout_s")
    if raw is None or not str(raw).strip():
        return _DEFAULT_TIMEOUT_S
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _DEFAULT_TIMEOUT_S
    return value if 0.1 <= value <= 30.0 else _DEFAULT_TIMEOUT_S


def _role_id_for(persona_id: str) -> str:
    """按 `kb_roles.source_persona_id` 找该人格绑定的知识角色；没有就返回空串。"""
    from db._conn import _get_conn

    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT id FROM kb_roles WHERE source_persona_id = ? AND enabled = 1 "
            "ORDER BY id LIMIT 1",
            (persona_id,),
        ).fetchone()
    except sqlite3.Error as e:
        logger.warning("读取人格 %s 绑定的知识角色失败: %s", persona_id, e)
        return ""
    finally:
        conn.close()
    return row["id"] if row else ""


async def build(persona_id: str, query: str, *, embed_client=None) -> str:
    """检索知识库 → 一条独立 system 消息（未命中 / 未授权 / 失败一律空串）。"""
    if not persona_id or not (query or "").strip():
        return ""
    persona = await asyncio.to_thread(db.get_bot_persona, persona_id)
    if not persona or not int(persona.get("knowledge_enabled") or 0):
        return ""

    role_id = await asyncio.to_thread(_role_id_for, persona_id)
    if not role_id:
        return ""
    scope = await asyncio.to_thread(kb_acl.load_role_scope, role_id)
    if scope not in _READABLE_SCOPES:
        return ""

    try:
        lines = await asyncio.wait_for(
            kb_retrieve.retrieve_for_injection(
                query, role_id=role_id, embed_client=embed_client
            ),
            timeout=_timeout_s(),
        )
    except asyncio.TimeoutError:
        logger.warning("陪聊知识召回超时(%.1fs)，本轮跳过知识注入", _timeout_s())
        return ""
    except Exception as exc:  # noqa: BLE001 —— 知识层任何异常都不该影响回复
        logger.warning("陪聊知识召回失败: %s", exc)
        return ""
    if not lines:
        return ""
    body = "\n".join(f"- {line}" for line in lines)
    return (
        "[知识] 这是你知识库里查到的内容（当事实用，别主动罗列，也别编造没查到的；"
        "引用时标 [kb:chunk_id]）：\n" + body
    )
