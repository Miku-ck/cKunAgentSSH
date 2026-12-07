"""文本类解析 —— md / txt / log / json / yaml / 代码 / 配置。

解码口径与 routes/chat.py 的上传通道一致：`data.decode("utf-8", errors="replace")`。
运维文档里混进半个 GBK 字节不该让整份知识解析失败，但也不能 strict 崩掉。

BOM 去掉：留着的话第一片的标题行会变成 `<BOM># 标题`，标题路径直接失真。
"""
from __future__ import annotations

_BOM = "\ufeff"


def parse_text_like(data: bytes, filename: str = "") -> str:
    """bytes → str。不做归一化（换行/缩进原样保留，偏移对原文负责）。"""
    text = data.decode("utf-8", errors="replace")
    if text.startswith(_BOM):
        text = text[1:]
    return text
