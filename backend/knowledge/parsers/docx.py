"""Word 解析（python-docx）—— 缺失依赖 / 损坏 / 提取不到文本一律显式失败。

本模块名为 docx，函数内的 `import docx` 是**绝对导入**（Python 3 默认），拿到的是
站点包里的 python-docx，不是本模块。
"""
from __future__ import annotations

import io

from . import ParseError


def parse_docx(data: bytes) -> str:
    """bytes → 段落文本 + 表格文本（运维文档的变更步骤常写在表格里，不能丢）。"""
    try:
        import docx  # noqa: PLC0415 — 惰性导入：缺依赖时才炸，且炸的是 ParseError
    except ImportError as e:
        raise ParseError("未安装 python-docx，无法解析 Word（pip install python-docx）") from e

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001 — 损坏/老版 .doc 都要变成可展示的中文原因
        raise ParseError(f"Word 解析失败（文件损坏或不是 .docx）: {e}") from e

    parts: list[str] = []
    for para in getattr(document, "paragraphs", []):
        line = (getattr(para, "text", "") or "").strip()
        if line:
            parts.append(line)

    for table in getattr(document, "tables", []):
        for row in getattr(table, "rows", []):
            cells = [(getattr(c, "text", "") or "").strip() for c in getattr(row, "cells", [])]
            line = " | ".join(c for c in cells if c)
            if line:
                parts.append(line)

    text = "\n".join(parts)
    if not text.strip():
        raise ParseError("Word 文档未提取到任何文本")
    return text
