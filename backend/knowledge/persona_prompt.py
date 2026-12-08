"""知识库问答的角色视角 prompt 装配（自包含）。

刻意不 import `bot.character` / `bot.chat_service`：CONTEXT.md 钉死「cKunBot 与运维
Agent 零打通」，知识库问答是跨线的中立能力，把 bot 的陪聊人设装配拖进来等于把陪聊的
话术与安全宪章一起灌进运维回答。这里只沿用同一套**分节原则**自己重写一遍：
身份最前、硬约束压尾 —— 首尾是模型记得最牢的两处，放最不能被忽略的内容
（原则出处见 `bot/chat_service.py` 的 `_system_prompt` 注释）。

分节顺序：
    1 身份 → 2 语气 → 3 价值观 → 4 风格 → 5 视角 → 6 引用纪律 → 7 知识切片 → 8 硬约束
其中 2/3/4 在字段为空时整节跳过（不留「语气：」这种空标题），6 与 8 恒存在。

依赖方向：只 import `agent.cost_tracker`（token 估算），不碰 `bot.*` / `routes.*` /
`agent.tools.*`。
"""
from __future__ import annotations

import logging
from collections.abc import Sequence

from agent.cost_tracker import estimate_tokens

logger = logging.getLogger(__name__)

DEFAULT_BUDGET_TOKENS = 1200

# 角色行没给 name 时的兜底：身份与视角两节都指着它说话，空着会让模型自造身份。
_FALLBACK_NAME = "知识库助手"

_CITE_RULE = (
    "引用纪律：每条结论后标 [kb:chunk_id]；切片里没有的内容一律说「知识库里没有」，不得推测。"
)
_HARD_LIMITS = (
    "硬约束：不得编造引用、不得跨角色泄露（本次可见范围已按角色裁剪）、不得执行任何命令。"
)
_NO_HITS = "知识切片：知识库里没有相关内容。"
_ALL_DROPPED = "知识切片：命中的切片全部超出 token 预算被裁剪，本次没有可引用的切片。"


def _field(obj: object, name: str, default: str = "") -> object:
    """取命中/角色上的字段：dict 与 sqlite3.Row 走键，普通对象走属性。"""
    try:
        value = obj[name]
    except (TypeError, KeyError, IndexError):
        # 不是「异常被吞掉」：命中行既可能是 dict / sqlite3.Row（走键），也可能是
        # dataclass / SimpleNamespace（走属性），键取不到是正常的形态差异而非故障，
        # 取不到再按属性拿，仍拿不到就落到 default（下方 return 统一处理 None）。
        value = getattr(obj, name, None)
    return default if value is None else value


def render_chunk(hit: object) -> str:
    """单条切片渲染：`[kb:{chunk_id}] ({heading})\\n{content}`；heading 为空省掉括号。"""
    chunk_id = _field(hit, "chunk_id")
    heading = str(_field(hit, "heading")).strip()
    content = _field(hit, "content")
    head = f"[kb:{chunk_id}]" + (f" ({heading})" if heading else "")
    return f"{head}\n{content}"


def _labeled(label: str, value: object) -> str:
    """`标签：正文`；正文为空则整节返回空串（调用方跳过，不留空标题）。"""
    text = str(value or "").strip()
    return f"{label}：{text}" if text else ""


def _pack_chunks(hits: Sequence[object], budget_tokens: int) -> tuple[list[str], list[str]]:
    """按命中顺序装切片，逐条累加 token；返回 (保留的渲染块, 被丢弃的 chunk_id)。

    超预算的切片 `continue` 跳过而**不是** `break`：命中按相关性降序来，但长短不定，
    前面一条超预算不代表后面都超，continue 才能把后面更短的命中留下来（同
    `agent/memory/retriever.py` 的 `retrieve_for_injection` 语义）。

    丢弃必须留日志：预算是按 token 算的，而切片长短由内容决定，一条完全合法的切片
    可以在小预算下永远不出现，用户看到的就是「明明有知识，它说没有」
    （同 `agent/memory/blocks.py` 的 `render_for_context` 教训）。
    """
    blocks: list[str] = []
    dropped: list[str] = []
    used = 0
    for hit in hits:
        block = render_chunk(hit)
        cost = estimate_tokens(block)
        if used + cost > budget_tokens:
            dropped.append(str(_field(hit, "chunk_id")))
            continue
        blocks.append(block)
        used += cost
    if dropped:
        logger.warning(
            "知识切片超预算被丢弃 %d 条（预算 %d token，已用 %d token）：%s",
            len(dropped), budget_tokens, used, ", ".join(dropped),
        )
    return blocks, dropped


def build_persona_prompt(
    role: dict,
    hits: Sequence[object],
    *,
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
) -> str:
    """装配知识库问答的 system prompt。

    role: kb_roles 的一行（dict，含 name/identity/tone/values_text/style）
    hits: 检索命中（每个至少带 chunk_id / heading / content 三个属性或键）
    """
    name = str(_field(role, "name")).strip() or _FALLBACK_NAME
    sections: list[str] = []

    who = f"身份：你是「{name}」。"
    identity = str(_field(role, "identity")).strip()
    if identity:
        who += identity
    sections.append(who)

    for label, key in (("语气", "tone"), ("价值观", "values_text"), ("风格", "style")):
        section = _labeled(label, _field(role, key))
        if section:
            sections.append(section)

    sections.append(
        f"视角：本次回答站在「{name}」的视角；只使用下方标注了 [kb:chunk_id] 的切片。"
    )
    sections.append(_CITE_RULE)

    hit_list = list(hits or ())
    blocks, _dropped = _pack_chunks(hit_list, budget_tokens)
    if blocks:
        sections.append("知识切片：\n" + "\n\n".join(blocks))
    else:
        # 区分「真没命中」与「命中了但全被预算裁掉」：后者说成「知识库里没有」是撒谎，
        # 而撒谎的正是这条 prompt 自己禁止的事。
        sections.append(_NO_HITS if not hit_list else _ALL_DROPPED)

    sections.append(_HARD_LIMITS)
    return "\n\n".join(sections)
