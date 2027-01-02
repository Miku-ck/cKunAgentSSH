"""PDF 渲染 — reportlab Platypus（可选依赖）；缺失依赖或中文字体显式失败。

口径：PDF 生成依赖 reportlab 与可用中文字体；任一不可用时抛 PdfUnavailableError
（中文原因 + 安装/替代建议），绝不在缺失依赖时静默产出空文件或伪装成功。
"""
from __future__ import annotations

import io
import logging
import os
import re
from typing import Any

logger = logging.getLogger(__name__)

MAX_PDF_CONTENT_CHARS = 100_000
MAX_PDF_TITLE_CHARS = 200
_TTF_FONT_NAME = "CJKFont"

_FONT_CANDIDATES: tuple[tuple[str, int], ...] = (
    ("C:/Windows/Fonts/msyh.ttc", 0),
    ("C:/Windows/Fonts/msyh.ttf", 0),
    ("C:/Windows/Fonts/simsun.ttc", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/arphic/uming.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
    ("/System/Library/Fonts/STHeiti Light.ttc", 0),
    ("/Library/Fonts/Arial Unicode.ttf", 0),
)

_INLINE_RE = re.compile(r"\*\*(.+?)\*\*|`([^`\n]+?)`|\*(?!\*)([^*\n]+?)\*(?!\*)")
_HR_RE = re.compile(r"^(?:-\s*){3,}$|^(?:\*\s*){3,}$|^(?:_\s*){3,}$")
_BULLET_RE = re.compile(r"^[-*+]\s+(.*)$")
_ORDERED_RE = re.compile(r"^(\d+)[.)]\s+(.*)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


class PdfUnavailableError(RuntimeError):
    """PDF 渲染不可用（缺少 reportlab 或中文字体）：显式失败，不静默降级。"""


def escape_pdf_text(text: str) -> str:
    """转义 reportlab Paragraph 的 XML 特殊字符（纯函数，可单测）。"""
    raw = "" if text is None else str(text)
    return raw.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def inline_markup(text: str) -> str:
    """Markdown 行内加粗/斜体/行内代码 → reportlab Paragraph 标记（先转义再映射）。"""
    escaped = escape_pdf_text(text)
    out: list[str] = []
    pos = 0
    for m in _INLINE_RE.finditer(escaped):
        out.append(escaped[pos:m.start()])
        if m.group(1) is not None:
            out.append(f"<b>{m.group(1)}</b>")
        elif m.group(2) is not None:
            out.append(f'<font color="#b91c1c">{m.group(2)}</font>')
        else:
            out.append(f"<i>{m.group(3)}</i>")
        pos = m.end()
    out.append(escaped[pos:])
    return "".join(out)


def bound_content(content: str, limit: int = MAX_PDF_CONTENT_CHARS) -> str:
    """限制 PDF 正文长度，避免超大输入拖垮渲染（纯函数，可单测）。"""
    text = "" if content is None else str(content)
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + "\n\n...（内容过长，已截断）"


def _load_reportlab() -> dict[str, Any]:
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import (
            HRFlowable,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )
    except ImportError as e:
        raise PdfUnavailableError(
            "PDF 生成不可用：未安装 reportlab 依赖（pip install reportlab）。"
            "请安装 reportlab 后重试，或改用 Word（docx）/ Markdown（md）格式交付。"
        ) from e
    return {
        "colors": colors,
        "A4": A4,
        "ParagraphStyle": ParagraphStyle,
        "mm": mm,
        "pdfmetrics": pdfmetrics,
        "UnicodeCIDFont": UnicodeCIDFont,
        "TTFont": TTFont,
        "HRFlowable": HRFlowable,
        "Paragraph": Paragraph,
        "SimpleDocTemplate": SimpleDocTemplate,
        "Spacer": Spacer,
        "Table": Table,
        "TableStyle": TableStyle,
    }


def _register_cjk_font(lib: dict[str, Any]) -> str:
    pdfmetrics = lib["pdfmetrics"]
    for path, index in _FONT_CANDIDATES:
        if not os.path.isfile(path):
            continue
        try:
            pdfmetrics.registerFont(lib["TTFont"](_TTF_FONT_NAME, path, subfontIndex=index))
            return _TTF_FONT_NAME
        except Exception as e:  # noqa: BLE001 — 单个字体文件不可用时尝试下一个候选
            logger.debug("PDF 字体候选不可用 %s: %s", path, e)
    try:
        pdfmetrics.registerFont(lib["UnicodeCIDFont"]("STSong-Light"))
        return "STSong-Light"
    except Exception as e:  # noqa: BLE001 — 所有中文字体不可用时显式拒绝
        raise PdfUnavailableError(
            "PDF 生成不可用：未找到可注册的中文字体（如 msyh.ttc / simsun.ttc / Noto Sans CJK），"
            "无法渲染中文 PDF。请安装系统中文字体，或改用 Word（docx）/ Markdown（md）格式交付。"
        ) from e


def _build_styles(lib: dict[str, Any], font_name: str) -> dict[str, Any]:
    ParagraphStyle = lib["ParagraphStyle"]
    colors = lib["colors"]
    return {
        "Title": ParagraphStyle(
            "PdfTitle", fontName=font_name, fontSize=20, leading=26,
            spaceAfter=12, alignment=1, textColor=colors.HexColor("#111827"),
        ),
        "H1": ParagraphStyle(
            "PdfH1", fontName=font_name, fontSize=17, leading=23,
            spaceBefore=10, spaceAfter=6, textColor=colors.HexColor("#111827"),
        ),
        "H2": ParagraphStyle(
            "PdfH2", fontName=font_name, fontSize=14, leading=19,
            spaceBefore=8, spaceAfter=4, textColor=colors.HexColor("#1f2937"),
        ),
        "H3": ParagraphStyle(
            "PdfH3", fontName=font_name, fontSize=12, leading=17,
            spaceBefore=6, spaceAfter=3, textColor=colors.HexColor("#1f2937"),
        ),
        "H4": ParagraphStyle(
            "PdfH4", fontName=font_name, fontSize=11, leading=15,
            spaceBefore=4, spaceAfter=2, textColor=colors.HexColor("#374151"),
        ),
        "Body": ParagraphStyle(
            "PdfBody", fontName=font_name, fontSize=10.5, leading=16,
            spaceAfter=6, textColor=colors.HexColor("#111827"),
        ),
        "List": ParagraphStyle(
            "PdfList", fontName=font_name, fontSize=10.5, leading=16,
            leftIndent=16, bulletIndent=4, spaceAfter=3, textColor=colors.HexColor("#111827"),
        ),
        "Quote": ParagraphStyle(
            "PdfQuote", fontName=font_name, fontSize=10, leading=15,
            leftIndent=16, spaceAfter=5, textColor=colors.HexColor("#4b5563"),
        ),
        "Code": ParagraphStyle(
            "PdfCode", fontName=font_name, fontSize=9, leading=13,
            leftIndent=8, backColor=colors.HexColor("#f3f4f6"), spaceBefore=4, spaceAfter=8,
        ),
        "Cell": ParagraphStyle(
            "PdfCell", fontName=font_name, fontSize=9, leading=12,
        ),
    }


def _table_rows(block_lines: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in block_lines:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
            continue
        rows.append(cells)
    return rows


def render_pdf(title: str, content: str) -> bytes:
    """把 Markdown/纯文本渲染为 PDF 字节流；依赖不可用时抛 PdfUnavailableError。"""
    lib = _load_reportlab()
    font_name = _register_cjk_font(lib)
    styles = _build_styles(lib, font_name)
    Paragraph = lib["Paragraph"]
    Table = lib["Table"]
    doc_title = ((title or "").strip() or "文档")[:MAX_PDF_TITLE_CHARS]
    body = bound_content(content)
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    story: list[Any] = [Paragraph(escape_pdf_text(doc_title), styles["Title"])]

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i].rstrip())
                i += 1
            if i < len(lines):
                i += 1
            if code_lines:
                block = "<br/>".join(escape_pdf_text(ln) for ln in code_lines)
                story.append(Paragraph(block, styles["Code"]))
            continue
        if stripped.startswith("|") and stripped.count("|") >= 2:
            block_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block_lines.append(lines[i])
                i += 1
            rows = _table_rows(block_lines)
            if rows:
                width = max(len(r) for r in rows)
                data = [
                    [Paragraph(inline_markup(r[c] if c < len(r) else ""), styles["Cell"]) for c in range(width)]
                    for r in rows
                ]
                table = Table(data, repeatRows=1)
                table.setStyle(lib["TableStyle"]([
                    ("GRID", (0, 0), (-1, -1), 0.5, lib["colors"].HexColor("#d1d5db")),
                    ("BACKGROUND", (0, 0), (-1, 0), lib["colors"].HexColor("#f3f4f6")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]))
                story.append(table)
                story.append(lib["Spacer"](1, 8))
            continue
        if _HR_RE.match(stripped):
            story.append(lib["HRFlowable"](width="100%", thickness=0.6, color=lib["colors"].HexColor("#d1d5db"), spaceBefore=4, spaceAfter=8))
            i += 1
            continue
        heading = _HEADING_RE.match(stripped)
        if heading:
            level = min(6, len(heading.group(1)))
            key = f"H{min(level, 4)}"
            story.append(Paragraph(inline_markup(heading.group(2)), styles[key]))
            i += 1
            continue
        bullet = _BULLET_RE.match(stripped)
        if bullet:
            story.append(Paragraph(inline_markup(bullet.group(1)), styles["List"], bulletText="•"))
            i += 1
            continue
        ordered = _ORDERED_RE.match(stripped)
        if ordered:
            story.append(Paragraph(inline_markup(ordered.group(2)), styles["List"], bulletText=f"{ordered.group(1)}."))
            i += 1
            continue
        if stripped.startswith(">"):
            story.append(Paragraph(inline_markup(stripped.lstrip(">").strip()), styles["Quote"]))
            i += 1
            continue
        story.append(Paragraph(inline_markup(stripped), styles["Body"]))
        i += 1

    buf = io.BytesIO()
    mm = lib["mm"]
    doc = lib["SimpleDocTemplate"](
        buf,
        pagesize=lib["A4"],
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=doc_title,
    )
    doc.build(story)
    data = buf.getvalue()
    if not data:
        raise PdfUnavailableError("PDF 生成失败：渲染结果为空，请重试或改用 docx / Markdown（md）格式交付。")
    return data
