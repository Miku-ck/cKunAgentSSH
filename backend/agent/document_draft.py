"""长文档草稿 — 提纲 → 分节生成 → 合并落盘，支持失败续跑。

草稿以 JSON 存在受控目录的 .drafts 子目录（doc_id/draft_id 均严格 12 位 hex），
按 conversation_id 可查最近未完成草稿，用于中断后的下一轮续写。finalize 成功后
经 document_store.save_document 合并落盘并删除草稿文件。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from agent.document_store import (
    MAX_CONTENT_CHARS,
    documents_dir,
    normalize_format,
)
from agent.document_validate import validate_document

_DRAFT_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_MAX_SECTIONS = 40
_MAX_OUTLINE_TITLE = 120


def _drafts_dir() -> Path:
    return documents_dir() / ".drafts"


def _draft_path(draft_id: str) -> Optional[Path]:
    if not _DRAFT_ID_RE.match(draft_id or ""):
        return None
    directory = _drafts_dir()
    path = directory / f"{draft_id}.json"
    try:
        root = directory.resolve()
        resolved = path.resolve()
    except OSError:
        return None
    if root not in resolved.parents:
        return None
    return path


def _write_draft(draft: dict[str, Any]) -> None:
    path = _draft_path(str(draft.get("id") or ""))
    if path is None:
        raise ValueError("非法草稿 id")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def create_draft(
    *,
    title: str,
    outline: list[str],
    fmt: str = "md",
    conversation_id: str = "",
    run_id: str = "",
) -> dict[str, Any]:
    """创建长文档草稿；outline 为有序章节标题列表。"""
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("文档标题不能为空")
    normalized = normalize_format(fmt or "md")
    if normalized is None:
        raise ValueError(f"不支持的文档格式: {fmt}")
    sections_outline: list[str] = []
    for raw in outline or []:
        item = str(raw or "").strip()
        if not item:
            continue
        sections_outline.append(item[:_MAX_OUTLINE_TITLE])
    if not sections_outline:
        raise ValueError("提纲不能为空：请提供至少一个章节标题")
    if len(sections_outline) > _MAX_SECTIONS:
        raise ValueError(f"提纲章节过多（上限 {_MAX_SECTIONS} 节）")
    now = int(time.time())
    draft = {
        "id": uuid.uuid4().hex[:12],
        "conversation_id": str(conversation_id or ""),
        "run_id": str(run_id or ""),
        "title": clean_title[:120],
        "format": normalized,
        "outline": sections_outline,
        "sections": {},
        "created_at": now,
        "updated_at": now,
    }
    _write_draft(draft)
    return draft


def get_draft(draft_id: str) -> Optional[dict[str, Any]]:
    """读取草稿（非法 id / 不存在 / 损坏返回 None）。"""
    path = _draft_path((draft_id or "").strip())
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or str(data.get("id") or "") != draft_id.strip():
        return None
    return data


def latest_draft_for_conversation(conversation_id: str) -> Optional[dict[str, Any]]:
    """当前会话最近更新的未完成草稿（续跑默认指向）。"""
    if not conversation_id:
        return None
    directory = _drafts_dir()
    if not directory.is_dir():
        return None
    latest: Optional[dict[str, Any]] = None
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if str(data.get("conversation_id") or "") != conversation_id:
            continue
        if latest is None or int(data.get("updated_at") or 0) >= int(latest.get("updated_at") or 0):
            latest = data
    return latest


def draft_progress(draft: dict[str, Any]) -> dict[str, Any]:
    """草稿完成度（章节编号从 1 开始）。"""
    outline = [str(x) for x in (draft.get("outline") or [])]
    sections = draft.get("sections") if isinstance(draft.get("sections"), dict) else {}
    completed: list[int] = []
    missing: list[int] = []
    for idx in range(1, len(outline) + 1):
        content = sections.get(str(idx))
        if isinstance(content, str) and content.strip():
            completed.append(idx)
        else:
            missing.append(idx)
    return {
        "total": len(outline),
        "completed": completed,
        "missing": missing,
        "outline": outline,
    }


def write_section(draft_id: str, section_index: int, content: str) -> dict[str, Any]:
    """写入/覆盖第 section_index 节（1-based），幂等可重试。"""
    draft = get_draft(draft_id)
    if draft is None:
        raise ValueError(f"草稿不存在或已失效: {draft_id}")
    outline = [str(x) for x in (draft.get("outline") or [])]
    try:
        idx = int(section_index)
    except (TypeError, ValueError):
        raise ValueError("section_index 必须是整数（从 1 开始）") from None
    if idx < 1 or idx > len(outline):
        raise ValueError(f"section_index 超出范围：应在 1..{len(outline)}")
    body = content if isinstance(content, str) else ""
    if not body.strip():
        raise ValueError("章节内容不能为空")
    sections = draft.get("sections") if isinstance(draft.get("sections"), dict) else {}
    sections = {str(k): str(v) for k, v in sections.items()}
    sections[str(idx)] = body
    total_chars = sum(len(v) for v in sections.values())
    if total_chars > MAX_CONTENT_CHARS:
        raise ValueError(f"文档内容过长（上限 {MAX_CONTENT_CHARS} 字符）")
    draft["sections"] = sections
    draft["updated_at"] = int(time.time())
    _write_draft(draft)
    return draft


def merge_draft(draft: dict[str, Any]) -> str:
    """合并草稿全部章节为完整正文；缺节时抛 ValueError 并列出缺失章节。"""
    outline = [str(x) for x in (draft.get("outline") or [])]
    sections = draft.get("sections") if isinstance(draft.get("sections"), dict) else {}
    progress = draft_progress(draft)
    missing = progress["missing"]
    if missing:
        detail = "、".join(f"第{i}节《{outline[i - 1]}》" for i in missing)
        raise ValueError(f"还有章节未完成：{detail}。请先补写后再合并。")
    parts = [f"# {str(draft.get('title') or '文档').strip()}"]
    for idx in range(1, len(outline) + 1):
        body = str(sections.get(str(idx)) or "").strip()
        parts.append(f"## {outline[idx - 1]}\n\n{body}")
    merged = "\n\n".join(parts).strip() + "\n"
    validation = validate_document(
        title=str(draft.get("title") or "文档"),
        content=merged,
        fmt=str(draft.get("format") or "md"),
    )
    if not validation.ok:
        raise ValueError(validation.error_message)
    return merged


def delete_draft(draft_id: str) -> None:
    path = _draft_path(draft_id)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # 清理型忽略：草稿删除失败不影响已落盘交付物，残留草稿可被后续清理
        pass
