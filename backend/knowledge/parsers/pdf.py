"""PDF 解析（pypdf）—— 缺失依赖 / 加密 / 零页 / 提取不到文本一律显式失败。

刻意不用 try-import 后静默返回空串：一篇「解析成功但内容为空」的知识入库后，
检索永远命中不了，用户还以为是知识库坏了 —— 降级必须显式。
"""
from __future__ import annotations

import io
import logging

from . import ParseError

logger = logging.getLogger(__name__)


def parse_pdf(data: bytes) -> str:
    """bytes → 各页文本（页间空行分隔）。"""
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise ParseError("未安装 pypdf，无法解析 PDF（pip install pypdf）") from e

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001 — 损坏/非 PDF 都要变成可展示的中文原因
        raise ParseError(f"PDF 解析失败（文件损坏或不是 PDF）: {e}") from e

    if getattr(reader, "is_encrypted", False):
        raise ParseError("PDF 已加密，无法解析（请先解除密码保护）")

    try:
        pages = list(reader.pages)
    except Exception as e:  # noqa: BLE001 — 同上，页面树损坏
        raise ParseError(f"PDF 页面读取失败（文件可能损坏）: {e}") from e
    if not pages:
        raise ParseError("PDF 没有任何页面")

    parts: list[str] = []
    for idx, page in enumerate(pages, 1):
        try:
            page_text = page.extract_text() or ""
        except Exception as e:  # noqa: BLE001 — 单页失败不该毁掉整篇，但必须留痕
            logger.warning("PDF 第 %d 页文本提取失败，跳过该页: %s", idx, e)
            continue
        if page_text.strip():
            parts.append(page_text.strip())

    text = "\n\n".join(parts)
    if not text.strip():
        raise ParseError("PDF 未提取到任何文本（可能是扫描图片版，需要 OCR）")
    return text
