"""知识库文档解析入口 —— bytes → 纯文本。

分派口径：**扩展名优先，其次 mime**（浏览器按扩展名猜 MIME，两者冲突时扩展名赢，
与 routes/chat.py 的上传通道同一条规则）。两者都不认识就抛 ParseError。

绝不静默产出空文档：依赖缺失（pypdf / python-docx）、加密、零页、提取不到文本
一律 ParseError —— 降级纪律要求「不知道」必须诚实上报，而不是入库一篇空知识。

子模块在 parse_document 内惰性导入：它们要从本模块拿 ParseError，模块级互导容易
在「有人直接 import knowledge.parsers.pdf」时撞上半初始化的父包。
"""
from __future__ import annotations


class ParseError(Exception):
    """解析失败 —— str(e) 是可以直接展示给用户的中文原因。"""


# ── 扩展名表（唯一事实源：新增类型只改这里 + 对应的解析器）──
_TEXT_EXTS = frozenset({
    ".txt", ".md", ".markdown", ".rst", ".log", ".text",
    ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".csv", ".tsv", ".env", ".properties", ".xml",
    ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".java", ".c", ".h",
    ".cpp", ".hpp", ".rs", ".rb", ".php", ".pl", ".sql", ".lua", ".vb",
})
_PDF_EXTS = frozenset({".pdf"})
_DOCX_EXTS = frozenset({".docx"})
_XLSX_EXTS = frozenset({".xlsx"})
_PPTX_EXTS = frozenset({".pptx"})
_HTML_EXTS = frozenset({".html", ".htm", ".xhtml"})

# mime 只在扩展名不认识时兜底
_MIME_KINDS = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "text/html": "html",
    "application/xhtml+xml": "html",
}
# 老版 Word（.doc，OLE 二进制）不在支持面内：python-docx 只吃 OOXML，
# 认进来只会得到一句含糊的「文件损坏」，不如在分派处直说。


def _ext_of(filename: str) -> str:
    """取小写扩展名；先做与 chat.py 同款的文件名消毒（去路径、取末段）。"""
    name = (filename or "").replace("\\", "/").split("/")[-1]
    dot = name.rfind(".")
    return name[dot:].lower() if dot > 0 else ""


def _kind_for(ext: str, mime: str) -> str | None:
    if ext in _PDF_EXTS:
        return "pdf"
    if ext in _DOCX_EXTS:
        return "docx"
    if ext in _XLSX_EXTS:
        return "xlsx"
    if ext in _PPTX_EXTS:
        return "pptx"
    if ext in _HTML_EXTS:
        return "html"
    if ext in _TEXT_EXTS:
        return "text"
    if ext:
        return None          # 扩展名明确但不认识：不再拿 mime 兜底（.exe 就是 .exe）
    if mime in _MIME_KINDS:
        return _MIME_KINDS[mime]
    if mime.startswith("text/"):
        return "text"
    if mime in ("application/json", "application/xml", "application/x-yaml"):
        return "text"
    return None


def parse_document(data: bytes, filename: str, mime: str = "") -> str:
    """按扩展名/mime 分派解析，返回纯文本；不支持的类型抛 ParseError。"""
    if not data:
        raise ParseError("文件内容为空")
    ext = _ext_of(filename)
    base = (mime or "").split(";", 1)[0].strip().lower()
    kind = _kind_for(ext, base)
    if kind is None:
        raise ParseError(
            f"不支持的文件类型 '{ext or filename}'（MIME: {base or '未知'}），"
            "仅支持 Markdown/文本/日志/JSON/YAML/代码、PDF、Word(.docx)、"
            "Excel(.xlsx)、PPT(.pptx) 与 HTML"
        )
    if kind == "pdf":
        from .pdf import parse_pdf
        return parse_pdf(data)
    if kind == "docx":
        from .docx import parse_docx
        return parse_docx(data)
    if kind == "xlsx":
        from .xlsx import parse_xlsx
        return parse_xlsx(data)
    if kind == "pptx":
        from .pptx import parse_pptx
        return parse_pptx(data)
    if kind == "html":
        from .html import parse_html
        return parse_html(data)
    from .text_like import parse_text_like
    return parse_text_like(data, filename)
