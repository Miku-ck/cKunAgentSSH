"""进入 system prompt 的不可信文本清洗（纯函数，零 I/O）。

背景：记忆检索行与画像块内容可来自历史工具输出、远端命令回显或模型写入
（memory_add / block_update），但它们会被拼进 ``role=system`` 或 system prompt 正文。
若原样保留换行与 ASCII 方括号段头，攻击者可借 ``\n\n[系统拦截] …`` / ``\n[任务性质] 可写``
伪造高优先级段头，或在消息流投影里把后续碎片顶成「基础系统提示词」。
清洗只作用在注入时的展示文本，不改数据库原文；段偏移/预算计算不受清洗影响。
"""
from __future__ import annotations

import re

# 行首（可含空白）的 [xxx] / 【xxx】 伪标签头，最长 24 字，与 stream._BRACKET_RE 对齐
_LINE_TAG_RE = re.compile(r"(?m)^(\s*)[\[【]([^\]\n】]{1,24})[\]】]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def neutralize_line_tags(text: str) -> str:
    """把行首伪标签的中括号换成全角 ``［…］``，保留行中 Markdown 链接 ``[text](url)``。"""
    if not text:
        return ""
    return _LINE_TAG_RE.sub(lambda m: f"{m.group(1)}［{m.group(2)}］", text)


def clean_memory_item(text: str) -> str:
    """单条检索记忆清洗：去控制字符、压平换行/空行为单行、全部方括号转全角。

    - 压成单行保证一条记忆对应一个列表项，不会凭空拆出 ``\n\n`` 新段落；
    - 方括号全部转全角（``［mem:…］`` 视觉不变），模型仍可读，但 ``startswith('[')``
      与 ``^\\[…\\]`` 段头解析都不会把记忆正文误认成系统标签。
    """
    s = _CTRL_RE.sub("", str(text or ""))
    s = " ".join(s.split())
    return s.replace("[", "［").replace("]", "］")


def sanitize_prompt_field(text: str) -> str:
    """把动态文本（目标/计划/摘要行/诊断摘录）安全嵌入提示词字段：压平换行 + 中和行首段头。

    与 ``clean_memory_item`` 的分工：这里**保留行内方括号**（``[nginx]``、Markdown
    链接等正常内容不误伤），只处理会改变段结构的两个面：
    - 换行/控制字符 → 单行：伪造不出新的列表项、步骤行或 ``\\n\\n`` 分段；
    - 行首 ``[xxx]`` → 全角：压平后只可能出现在位置 0 的伪段头标签被中和，
      模型不会把它读成 ``[系统拦截]`` / ``[任务性质]`` / ``[上下文摘要]`` 这类受信任段头。

    用于嵌入 system prompt 段（``[目标]``/``[计划]``）或带受信任前缀注入消息
    （``[上下文摘要]``/``[目标验收]``）的字段；纯函数、幂等。
    """
    s = _CTRL_RE.sub("", str(text or ""))
    # 先中和各原始行首的伪标签，再压平换行：反序会让行首标签退化为行内文本而漏掉
    s = neutralize_line_tags(s)
    return " ".join(s.split())
