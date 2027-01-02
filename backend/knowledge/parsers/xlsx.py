"""Excel 解析（纯标准库 OOXML）—— 缺失依赖不适用，损坏/空内容显式失败。"""
from __future__ import annotations

from . import ParseError


def parse_xlsx(data: bytes) -> str:
    from ooxml import extract_document_text

    try:
        return extract_document_text("xlsx", data)
    except ValueError as e:
        raise ParseError(f"Excel 解析失败: {e}") from e
