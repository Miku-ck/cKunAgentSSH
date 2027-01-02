"""文档交付物存储 — 受控目录、命名清洗与下载解析（document_generate 与下载路由共用）。

安全边界：
- 只写入后端受控目录（默认 ~/.ckunagentic/documents，可用 CKUN_DOCUMENTS_DIR 覆盖）；
  不接受模型传入的任意输出路径；
- 磁盘文件名 = "{doc_id}__{安全标题}{ext}"，doc_id 为 12 位十六进制，
  下载路由按 doc_id 精确匹配并校验路径仍位于受控目录内（防目录穿越）；
- 同名文件因 doc_id 前缀天然不冲突，无需覆盖用户已有文档。
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# 支持格式：Markdown（默认）/ 纯文本 / Word(docx) / PDF / Excel(xlsx) / PPT(pptx)；
# Office 三格式由 backend/ooxml.py 用标准库渲染为真实 OOXML 文件；
# PDF 由 backend/agent/pdf_render.py 经可选依赖 reportlab 渲染（缺失时显式拒绝）。
FORMAT_EXT: dict[str, str] = {
    "md": ".md", "txt": ".txt", "docx": ".docx", "pdf": ".pdf",
    "xlsx": ".xlsx", "pptx": ".pptx",
}
_FORMAT_ALIASES: dict[str, str] = {"markdown": "md", "text": "txt", "plain": "txt"}
ALLOWED_FORMATS = tuple(FORMAT_EXT.keys())

MAX_CONTENT_CHARS = 200_000
MAX_FILE_BYTES = 2 * 1024 * 1024

_DOC_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_SAFE_NAME_RE = re.compile(r"[^\w\u4e00-\u9fff.\- ]+", re.UNICODE)


def documents_dir() -> Path:
    """受控文档目录（每次读取，便于测试用环境变量切换）。"""
    override = os.environ.get("CKUN_DOCUMENTS_DIR", "").strip()
    base = Path(override) if override else Path.home() / ".ckunagentic" / "documents"
    return base


def normalize_format(raw: str) -> Optional[str]:
    value = (raw or "").strip().lower().lstrip(".")
    value = _FORMAT_ALIASES.get(value, value)
    return value if value in FORMAT_EXT else None


def _safe_stem(title: str, filename: str = "") -> str:
    source = (filename or "").strip()
    if source:
        source = Path(source.replace("\\", "/")).name
        source = re.sub(r"\.[A-Za-z0-9]{1,8}$", "", source)
    if not source:
        source = (title or "").strip()
    cleaned = _SAFE_NAME_RE.sub("_", source).strip(" ._-")
    cleaned = re.sub(r"_+", "_", cleaned)
    return (cleaned or "document")[:80]


def save_document(
    *,
    title: str,
    content: str,
    fmt: str,
    filename: str = "",
    version: int = 1,
    parent_id: str = "",
) -> dict[str, Any]:
    """写入受控目录并返回元数据（失败抛 ValueError/OSError 由调用方转 ToolResult）。

    返回的 dict 含内部字段 ``path`` / ``sha256``（仅后端与索引使用）；
    对外交付物契约一律经 ``public_artifact()`` 剥离，禁止把 ``path`` 透给 SSE/前端。
    """
    normalized = normalize_format(fmt)
    if normalized is None:
        raise ValueError(f"不支持的文档格式: {fmt}")
    if not content or not content.strip():
        raise ValueError("文档内容不能为空")
    if len(content) > MAX_CONTENT_CHARS:
        raise ValueError(f"文档内容过长（上限 {MAX_CONTENT_CHARS} 字符）")
    if normalized == "pdf":
        from agent.pdf_render import render_pdf
        encoded = render_pdf(title or "document", content)
    elif normalized in ("docx", "xlsx", "pptx"):
        from ooxml import render_document
        encoded = render_document(normalized, title or "document", content)
    else:
        encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("文档体积超过上限（2MB）")

    doc_id = uuid.uuid4().hex[:12]
    stem = _safe_stem(title, filename)
    ext = FORMAT_EXT[normalized]
    disk_name = f"{doc_id}__{stem}{ext}"
    directory = documents_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / disk_name
    # 理论上 doc_id 唯一；极端碰撞时重生成一次
    if target.exists():
        doc_id = uuid.uuid4().hex[:12]
        disk_name = f"{doc_id}__{stem}{ext}"
        target = directory / disk_name
    target.write_bytes(encoded)
    return {
        "id": doc_id,
        "title": (title or stem).strip()[:120],
        "format": normalized,
        "filename": f"{stem}{ext}",
        "path": str(target),
        "size_bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "download_url": f"/api/documents/{doc_id}/download",
        "created_at": int(time.time()),
        "version": max(1, int(version or 1)),
        "parent_id": str(parent_id or ""),
    }


# 对外交付物契约（SSE / 消息快照 / 前端类型）：绝不含磁盘绝对路径与哈希。
_PUBLIC_ARTIFACT_KEYS = (
    "id", "title", "format", "filename", "size_bytes",
    "download_url", "created_at", "version", "parent_id",
)


def public_artifact(meta: dict[str, Any]) -> dict[str, Any]:
    """剥离内部字段，只保留公开交付物元数据。"""
    return {key: meta[key] for key in _PUBLIC_ARTIFACT_KEYS if key in meta}


def _extract_pdf_text(raw: bytes) -> str:
    """用 pypdf 提取 PDF 文本；缺失依赖/加密/损坏/无文本均显式抛 ValueError。"""
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise ValueError(
            "未安装 pypdf，无法读取 PDF 内容（pip install pypdf）；"
            "请安装后重试，或下载 PDF 直接查看。"
        ) from e
    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception as e:  # noqa: BLE001 — 损坏/非 PDF 转为明确中文原因
        raise ValueError(f"PDF 解析失败（文件损坏或不是 PDF）: {e}") from e
    if getattr(reader, "is_encrypted", False):
        raise ValueError("PDF 已加密，无法读取内容（请先解除密码保护）")
    try:
        pages = list(reader.pages)
    except Exception as e:  # noqa: BLE001 — 页面树损坏转为明确中文原因
        raise ValueError(f"PDF 页面读取失败（文件可能损坏）: {e}") from e
    if not pages:
        raise ValueError("PDF 没有任何页面")
    parts: list[str] = []
    for idx, page in enumerate(pages, 1):
        try:
            page_text = page.extract_text() or ""
        except Exception as e:  # noqa: BLE001 — 单页失败不留掉整篇，但必须留痕
            logger.warning("PDF 第 %d 页文本提取失败，跳过该页: %s", idx, e)
            continue
        if page_text.strip():
            parts.append(page_text.strip())
    text = "\n\n".join(parts)
    if not text.strip():
        raise ValueError("PDF 未提取到任何文本（可能是扫描图片版，需要 OCR）")
    return text


def read_document_text(path: Path, fmt: str = "") -> str:
    """读取受控文档的可编辑/可预览文本（md/txt 原文；Office 走 OOXML；PDF 走 pypdf）。"""
    normalized = normalize_format(fmt or path.suffix.lstrip("."))
    if normalized is None:
        raise ValueError(f"不支持的文档格式: {fmt or path.suffix}")
    raw = path.read_bytes()
    if normalized in ("md", "txt"):
        return raw.decode("utf-8", errors="replace")
    if normalized == "pdf":
        return _extract_pdf_text(raw)
    from ooxml import extract_document_text
    return extract_document_text(normalized, raw)


def resolve_document(doc_id: str) -> Optional[tuple[Path, str]]:
    """按 doc_id 在受控目录内查找文件，返回 (路径, 下载文件名)；不存在返回 None。"""
    if not _DOC_ID_RE.match(doc_id or ""):
        return None
    directory = documents_dir()
    if not directory.is_dir():
        return None
    for candidate in directory.glob(f"{doc_id}__*"):
        try:
            resolved = candidate.resolve()
            root = directory.resolve()
        except OSError:
            continue
        if root not in resolved.parents:
            continue  # 符号链接越界：忽略
        name = candidate.name[len(doc_id) + 2:] or candidate.name
        return candidate, name
    return None
