"""文档交付物路由 — 下载 / 列表 / 删除

- 文档由 agent 工具 document_generate / document_update 写入受控目录
  （agent/document_store.py），索引写 db/document_index.py（documents 表）。
- 下载按 doc_id 精确查找，不暴露目录遍历，也不返回磁盘绝对路径。
- 列表只返回公开 artifact 字段（无磁盘 path / sha256）。
- 删除：移除受控目录文件 + 索引软删除；删除后下载返回 404（消息卡片提示失效）。
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from agent.document_store import read_document_text, resolve_document
from db import document_index

logger = logging.getLogger(__name__)
router = APIRouter()

_MEDIA_TYPES = {
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
_MD_BULLET_RE = re.compile(r"^[-*+]\s+(.*)$")
_MD_ORDERED_RE = re.compile(r"^\d+[.)]\s+(.*)$")
_MD_HR_RE = re.compile(r"^(?:-\s*){3,}$|^(?:\*\s*){3,}$|^(?:_\s*){3,}$")


def _structured_preview(fmt: str, content: str) -> dict[str, Any]:
    """把预览文本解析为确定性结构块（标题/列表/表格行/引用/代码），供前端结构化展示。"""
    blocks: list[dict[str, Any]] = []
    outline: list[str] = []
    in_code = False
    for raw in (content or "").splitlines():
        stripped = raw.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code = not in_code
            blocks.append({"type": "code", "text": stripped})
            continue
        if in_code:
            blocks.append({"type": "code_line", "text": raw.rstrip()})
            continue
        if not stripped:
            continue
        heading = _MD_HEADING_RE.match(stripped)
        if heading:
            text = heading.group(2).strip()
            blocks.append({"type": "heading", "level": len(heading.group(1)), "text": text})
            outline.append(text)
            continue
        bullet = _MD_BULLET_RE.match(stripped)
        if bullet:
            blocks.append({"type": "bullet", "text": bullet.group(1).strip()})
            continue
        ordered = _MD_ORDERED_RE.match(stripped)
        if ordered:
            blocks.append({"type": "ordered", "text": ordered.group(1).strip()})
            continue
        if _MD_HR_RE.match(stripped):
            blocks.append({"type": "hr", "text": ""})
            continue
        if stripped.startswith("|") and stripped.count("|") >= 2:
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
                continue
            blocks.append({"type": "table_row", "text": " | ".join(cells), "cells": cells})
            continue
        if stripped.startswith(">"):
            blocks.append({"type": "quote", "text": stripped.lstrip(">").strip()})
            continue
        blocks.append({"type": "paragraph", "text": stripped})
    return {
        "format": fmt,
        "outline": outline[:50],
        "blocks": blocks[:200],
        "truncated": len(blocks) > 200,
    }


def _version_chain(
    doc_id: str, row: dict[str, Any] | None, fallback: dict[str, Any],
) -> list[dict[str, Any]]:
    """沿 parent_id 回溯版本链（旧 → 新）；无索引时退回当前文件元数据。"""
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    cursor = doc_id
    current = row if row and str(row.get("id") or "") == doc_id else document_index.get_document(doc_id)
    while current is not None and cursor and cursor not in seen:
        seen.add(cursor)
        chain.append(_public_from_row(current))
        parent = str(current.get("parent_id") or "")
        if not parent:
            break
        cursor = parent
        current = document_index.get_document(parent)
    if not chain:
        chain.append(fallback)
    chain.sort(key=lambda item: (
        int(item.get("version") or 1),
        int(item.get("created_at") or 0),
        str(item.get("id") or ""),
    ))
    return chain


def _public_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """索引行 → 公开 artifact（字段与 document_store.public_artifact 对齐）。"""
    doc_id = str(row.get("id") or "")
    return {
        "id": doc_id,
        "title": str(row.get("title") or ""),
        "format": str(row.get("format") or ""),
        "filename": str(row.get("filename") or ""),
        "size_bytes": int(row.get("size_bytes") or 0),
        "download_url": f"/api/documents/{doc_id}/download",
        "created_at": int(row.get("created_at") or 0),
        "version": max(1, int(row.get("version") or 1)),
        "parent_id": str(row.get("parent_id") or ""),
    }


@router.get("/documents")
async def list_documents(
    conversation_id: str = "", limit: int = 50, offset: int = 0,
):
    rows = await asyncio.to_thread(
        document_index.list_documents, conversation_id, limit, offset,
    )
    return {"items": [_public_from_row(r) for r in rows]}


@router.get("/documents/{doc_id}/preview")
async def preview_document(doc_id: str, max_chars: int = 20000):
    """返回文档文本预览（md/txt 原文；Office 提取纯文本）；不暴露磁盘路径。"""
    row = await asyncio.to_thread(document_index.get_document, doc_id)
    if row and row.get("deleted_at"):
        raise HTTPException(status_code=404, detail="文档不存在或已失效")
    found = await asyncio.to_thread(resolve_document, doc_id)
    if not found:
        raise HTTPException(status_code=404, detail="文档不存在或已失效")
    path, filename = found
    fmt = path.suffix.lower().lstrip(".")
    content_error = ""
    try:
        text = await asyncio.to_thread(read_document_text, path, fmt)
    except ValueError as e:
        if fmt != "pdf":
            logger.warning("[documents] 预览读取失败 id=%s: %s", doc_id, e)
            raise HTTPException(status_code=500, detail="文档读取失败，请稍后重试") from e
        # PDF 文本读取依赖 pypdf：缺失/加密/扫描件时仍返回元数据，前端可走 blob 内嵌预览
        logger.warning("[documents] PDF 预览文本读取失败 id=%s: %s", doc_id, e)
        text = ""
        content_error = str(e)
    except Exception as e:  # noqa: BLE001 — 读取失败转为明确中文错误，不把内部路径回传
        logger.warning("[documents] 预览读取失败 id=%s: %s", doc_id, e)
        raise HTTPException(status_code=500, detail="文档读取失败，请稍后重试") from e
    try:
        limit = max(1000, min(50000, int(max_chars or 20000)))
    except (TypeError, ValueError):
        limit = 20000
    truncated = len(text) > limit
    content = text[:limit]
    title = str((row or {}).get("title") or Path(filename).stem)
    display_format = str((row or {}).get("format") or fmt)
    display_filename = str((row or {}).get("filename") or filename)
    version = max(1, int((row or {}).get("version") or 1))
    size_bytes = path.stat().st_size
    fallback = {
        "id": doc_id,
        "title": title,
        "format": display_format,
        "filename": display_filename,
        "size_bytes": size_bytes,
        "download_url": f"/api/documents/{doc_id}/download",
        "created_at": int((row or {}).get("created_at") or path.stat().st_mtime),
        "version": version,
        "parent_id": str((row or {}).get("parent_id") or ""),
    }
    versions = await asyncio.to_thread(_version_chain, doc_id, row, fallback)
    payload: dict[str, Any] = {
        "id": doc_id,
        "title": title,
        "format": display_format,
        "filename": display_filename,
        "size_bytes": size_bytes,
        "version": version,
        "content": content,
        "truncated": truncated,
        "structured": _structured_preview(fmt, content),
        "versions": versions,
    }
    if content_error:
        payload["content_error"] = content_error
    return payload


@router.get("/documents/{doc_id}/download")
async def download_document(doc_id: str):
    found = await asyncio.to_thread(resolve_document, doc_id)
    if not found:
        raise HTTPException(status_code=404, detail="文档不存在或已失效")
    path, filename = found
    media_type = _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type, filename=filename)


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str):
    found = await asyncio.to_thread(resolve_document, doc_id)
    row = await asyncio.to_thread(document_index.get_document, doc_id)
    if row and row.get("deleted_at"):
        row = None  # 已软删除视为不存在（重复删除返回 404）
    if not found and not row:
        raise HTTPException(status_code=404, detail="文档不存在或已失效")
    if found:
        path, _ = found
        try:
            await asyncio.to_thread(path.unlink, True)
        except OSError as e:
            raise HTTPException(status_code=500, detail=f"删除文档文件失败: {e}") from e
    await asyncio.to_thread(document_index.mark_deleted, doc_id)
    return {"id": doc_id, "deleted": True}
