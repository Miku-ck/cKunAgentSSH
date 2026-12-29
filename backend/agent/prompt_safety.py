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
