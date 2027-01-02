"""文档工具 — document_generate / document_update / document_read

- document_generate：把模型撰写的文档内容写入后端受控目录并返回可下载交付物。
  默认 Markdown（md），支持 txt / docx / pdf / xlsx / pptx（Office 三格式渲染为真实
  OOXML 文件；PDF 经可选依赖 reportlab 渲染，缺失时显式拒绝并提示改用 docx/md）。
- document_update：基于已有文档生成新版本（改正文/标题/格式转换），旧版本保留可访问；
  content 可省略（沿用原文，用于仅改格式/标题的转换）。
- document_read：读取 docx / xlsx / pptx / pdf 及受控目录中的 md / txt（本地路径只收 Office
  与 PDF），可按 document_id 或当前会话最近产物读取，提取文本供模型核对或总结。
- 风险等级 safe：按用户口径「生成/更新文档不审批」，完成后返回文件信息与公开 artifact。
- 只写受控目录（见 agent/document_store.py），不接受任意输出路径；公开 artifact
  不含磁盘 path（经 public_artifact 剥离），内部索引写入 db/document_index.py。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from agent.document_store import (
    ALLOWED_FORMATS,
    normalize_format,
    public_artifact,
    read_document_text,
    resolve_document,
    save_document,
)
from agent.document_validate import validate_document
from agent.pdf_render import PdfUnavailableError
from agent.tools import BaseTool, ToolContext, ToolMeta, ToolResult

logger = logging.getLogger(__name__)


def _record_index(context: ToolContext, meta: dict) -> None:
    """写文档索引（尽力而为：库未初始化/写失败只记日志，不影响交付物返回）。"""
    try:
        from db import document_index
        document_index.record_document(
            meta,
            conversation_id=getattr(context, "conversation_id", "") or "",
            run_id=getattr(context, "agent_run_id", "") or "",
        )
    except Exception as e:  # noqa: BLE001 — 索引是辅助能力，缺失时多轮上下文降级
        logger.debug("文档索引记录失败（不影响本次交付）: %s", e)


def _load_existing(doc_id: str) -> dict | None:
    """读取已有文档元数据：受控目录文件为主，索引可补 title/version/parent_id。"""
    found = resolve_document(doc_id)
    if not found:
        return None
    path, filename = found
    info: dict = {
        "id": doc_id,
        "path": str(path),
        "filename": filename,
        "format": path.suffix.lower().lstrip("."),
        "title": Path(filename).stem,
        "version": 1,
        "parent_id": "",
    }
    try:
        from db import document_index
        row = document_index.get_document(doc_id)
    except Exception as e:  # noqa: BLE001 — 索引不可用时回退目录元数据
        logger.debug("文档索引查询失败，回退目录元数据: %s", e)
        row = None
    if row:
        if row.get("deleted_at"):
            return None  # 已删除产物：按不存在处理，避免从已删文档派生新版本
        info["title"] = row.get("title") or info["title"]
        info["format"] = row.get("format") or info["format"]
        info["version"] = int(row.get("version") or 1)
        info["parent_id"] = str(row.get("parent_id") or "")
    return info


def _read_existing_text(info: dict) -> str:
    """读出已有文档的可编辑文本（统一走 document_store.read_document_text）。"""
    return read_document_text(Path(info["path"]), str(info.get("format") or ""))


def _latest_doc_id(context: ToolContext) -> str:
    """当前会话最近一份文档 id（无索引/无会话时返回空串）。"""
    conversation_id = str(getattr(context, "conversation_id", "") or "")
    if not conversation_id:
        return ""
    try:
        from db import document_index
        row = document_index.get_latest_for_conversation(conversation_id)
    except Exception as e:  # noqa: BLE001 — 无索引时按「没有最近文档」处理
        logger.debug("查询会话最近文档失败: %s", e)
        return ""
    return str((row or {}).get("id") or "")



class DocumentGenerateTool(BaseTool):
    """生成文档文件并返回下载链接。"""

    name = "document_generate"
    description = (
        "把完整文档内容写入后端文档目录，生成可下载的文档交付物（默认 Markdown，"
        "支持 md / txt / docx / pdf / xlsx / pptx；PDF 需 reportlab，缺失时会明确提示）。"
        "当用户要求生成文档、报告、方案、手册、README、Word/Excel/PPT/PDF 等交付物时调用："
        "先收集真实事实并组织好正文，再把完整正文作为 content 传入（docx 识别 Markdown 标题/"
        "有序/无序列表/表格/加粗斜体；xlsx 识别 Markdown 表格、CSV/TSV、JSON 数组与 ## 多工作表；"
        "pptx 按 --- 或 #/## 标题分页，- 开头为要点，> 开头为演讲者备注；pdf 识别 Markdown 标题/"
        "列表/段落）。"
        "不要只把正文粘贴在回复里而不调用本工具。生成免审批，成功后返回文件名与格式，"
        "下载卡片由界面展示；请简要说明内容要点并告知用户可点击下方卡片下载，不要输出内部路径或链接。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "文档标题（用于文件名与展示）"},
            "content": {"type": "string", "description": "文档完整正文（Markdown 或纯文本）"},
            "format": {
                "type": "string",
                "enum": list(ALLOWED_FORMATS),
                "description": "文档格式，默认 md；可选 txt / docx / pdf / xlsx / pptx",
            },
            "filename": {
                "type": "string",
                "description": "可选：建议文件名（不含路径，扩展名按 format 自动补齐）",
            },
        },
        "required": ["title", "content"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=False, idempotent=False)

    async def execute(
        self,
        context: ToolContext,
        title: str,
        content: str,
        format: str = "md",
        filename: str = "",
    ) -> ToolResult:
        title = (title or "").strip()
        body = content if isinstance(content, str) else ""
        validation = validate_document(
            title=title, content=body, fmt=format or "md", filename=filename or "",
        )
        if not validation.ok:
            return ToolResult(False, "", validation.error_message, priority="high")
        fmt = normalize_format(format or "md")
        if fmt is None:
            return ToolResult(False, "", f"不支持的文档格式: {format}", priority="high")
        try:
            meta = await asyncio.to_thread(
                save_document, title=title, content=body, fmt=fmt, filename=filename or "",
            )
        except PdfUnavailableError as e:
            return ToolResult(False, "", str(e), priority="high")
        except ValueError as e:
            return ToolResult(False, "", str(e), priority="high")
        except Exception as e:  # noqa: BLE001 — 存储异常转为工具失败回灌模型，不炸 run
            logger.warning("document_generate 写入失败: %s", e)
            return ToolResult(False, "", f"文档写入失败: {e}", priority="high")

        await asyncio.to_thread(_record_index, context, meta)
        artifact = public_artifact(meta)
        size_kb = artifact["size_bytes"] / 1024.0
        output = (
            f"文档已生成：{artifact['filename']}\n"
            f"格式：{artifact['format']} · 大小：{size_kb:.1f} KB · 标题：{artifact['title']}\n"
            "界面会在回复下方展示下载卡片。请简要说明文档内容要点，并告知用户可点击下方卡片下载；"
            "不要在回复中输出内部 API 路径或下载链接。"
        )
        return ToolResult(True, output, artifact=artifact)


class DocumentUpdateTool(BaseTool):
    """基于已有文档生成新版本（修改正文/标题/格式转换），旧版本保留可访问。"""

    name = "document_update"
    description = (
        "基于当前会话已生成的文档生成新版本（旧版本保留）。用于用户要求修改/续写/润色"
        "上一份文档，或把它转成其他格式（如 Markdown → Word/PDF/Excel/PPT）。"
        "传 document_id（省略时取当前会话最近一份文档）；改内容时传新的完整 content；"
        "仅改标题或格式时 content 可省略，工具会沿用原文档正文。"
        "xlsx/pptx/pdf 的正文语法与 document_generate 一致。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "document_id": {"type": "string", "description": "要修改/转换的已有文档 id（省略则取当前会话最近一份文档）"},
            "content": {"type": "string", "description": "可选：新的完整正文（省略则沿用原文档正文）"},
            "title": {"type": "string", "description": "可选：新标题（省略则保留原标题）"},
            "format": {
                "type": "string",
                "enum": list(ALLOWED_FORMATS),
                "description": "可选：目标格式（省略则保持原格式）",
            },
            "filename": {"type": "string", "description": "可选：新文件名（不含路径，扩展名按 format 自动补齐）"},
        },
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=False, idempotent=False)

    async def execute(
        self,
        context: ToolContext,
        document_id: str = "",
        content: str = "",
        title: str = "",
        format: str = "",
        filename: str = "",
    ) -> ToolResult:
        doc_id = (document_id or "").strip()
        if not doc_id:
            doc_id = await asyncio.to_thread(_latest_doc_id, context)
            if not doc_id:
                return ToolResult(
                    False, "",
                    "请提供 document_id（当前会话没有最近生成的文档）。",
                    priority="high",
                )
        old = await asyncio.to_thread(_load_existing, doc_id)
        if old is None:
            return ToolResult(
                False, "", f"文档不存在或已失效: {doc_id}。请确认 document_id 或先重新生成文档。",
                priority="high",
            )
        old_format = str(old.get("format") or "md")
        target_fmt = normalize_format(format or old_format)
        if target_fmt is None:
            bad = validate_document(title="x", content="x", fmt=format)
            return ToolResult(False, "", bad.error_message, priority="high")
        body = content if isinstance(content, str) and content.strip() else ""
        if not body:
            try:
                body = await asyncio.to_thread(_read_existing_text, old)
            except ValueError as e:
                return ToolResult(False, "", f"读取原文档失败: {e}", priority="high")
            except Exception as e:  # noqa: BLE001 — 原文档缺失/损坏转为工具失败回灌模型
                logger.warning("document_update 读取原文档失败: %s", e)
                return ToolResult(False, "", f"读取原文档失败: {e}", priority="high")
        new_title = (title or "").strip() or str(old.get("title") or "文档")
        new_filename = (filename or "").strip() or str(old.get("filename") or "")
        validation = validate_document(
            title=new_title, content=body, fmt=target_fmt, filename=new_filename,
        )
        if not validation.ok:
            return ToolResult(False, "", validation.error_message, priority="high")
        old_version = int(old.get("version") or 1)
        try:
            meta = await asyncio.to_thread(
                save_document,
                title=new_title,
                content=body,
                fmt=target_fmt,
                filename=new_filename,
                version=old_version + 1,
                parent_id=doc_id,
            )
        except PdfUnavailableError as e:
            return ToolResult(False, "", str(e), priority="high")
        except ValueError as e:
            return ToolResult(False, "", str(e), priority="high")
        except Exception as e:  # noqa: BLE001 — 存储异常转为工具失败回灌模型，不炸 run
            logger.warning("document_update 写入失败: %s", e)
            return ToolResult(False, "", f"文档写入失败: {e}", priority="high")

        await asyncio.to_thread(_record_index, context, meta)
        artifact = public_artifact(meta)
        size_kb = artifact["size_bytes"] / 1024.0
        output = (
            f"文档已更新（第 {artifact['version']} 版，基于文档 {doc_id}）：{artifact['filename']}\n"
            f"格式：{artifact['format']} · 大小：{size_kb:.1f} KB · 标题：{artifact['title']}\n"
            "旧版本仍保留。界面会在回复下方展示新版本的下载卡片；请简要说明改动要点，"
            "并告知用户可点击下方卡片下载，不要输出内部 API 路径或下载链接。"
        )
        return ToolResult(True, output, artifact=artifact)


_READ_FORMATS = ("docx", "xlsx", "pptx", "pdf")


class DocumentReadTool(BaseTool):
    """读取文档内容并提取文本（Office / PDF + 受控目录 md/txt）。"""

    name = "document_read"
    description = (
        "读取文档内容并提取文本。支持 Word(.docx)、Excel(.xlsx)、PPT(.pptx)、PDF(.pdf) 以及本平台生成的"
        " Markdown/纯文本（md/txt）；PDF 读取依赖 pypdf，缺失时会明确提示。可传 document_id 读取已生成文档；"
        "都不传时读取当前会话最近生成的文档；也可传本地 Office/PDF 文件 path（.docx/.xlsx/.pptx/.pdf）。"
        "内容过长时可用 max_chars 截断。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "document_id": {"type": "string", "description": "已生成文档的 id（受控目录内；省略则取当前会话最近文档）"},
            "path": {"type": "string", "description": "本地 Office/PDF 文档路径（.docx/.xlsx/.pptx/.pdf）"},
            "max_chars": {"type": "integer", "description": "返回文本上限（默认 12000，最大 50000）"},
        },
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=True, idempotent=True)

    async def execute(
        self,
        context: ToolContext,
        document_id: str = "",
        path: str = "",
        max_chars: int = 12000,
    ) -> ToolResult:
        from ooxml import extract_document_text

        doc_id = (document_id or "").strip()
        raw_path = (path or "").strip()
        if not doc_id and not raw_path:
            doc_id = await asyncio.to_thread(_latest_doc_id, context)
            if not doc_id:
                return ToolResult(
                    False, "",
                    "请提供 document_id 或 path（当前会话没有最近生成的文档）。",
                    priority="high",
                )
        if doc_id:
            found = resolve_document(doc_id)
            if not found:
                return ToolResult(False, "", "文档不存在或已失效。", priority="high")
            file_path, filename = found
        else:
            file_path = Path(raw_path)
            filename = file_path.name
        fmt = file_path.suffix.lower().lstrip(".")
        # 本地 path 只收 Office（md/txt 走 file_read）；受控目录文档 id 允许 md/txt
        allowed = _READ_FORMATS + (("md", "txt") if doc_id else ())
        if fmt not in allowed:
            return ToolResult(
                False, "",
                "document_read 仅支持 docx / xlsx / pptx / pdf（受控文档 id 还支持 md/txt）；"
                "本地 Markdown/纯文本请用 file_read。",
                priority="high",
            )
        if not file_path.is_file():
            return ToolResult(False, "", f"文件不存在: {filename}", priority="high")
        try:
            if fmt == "pdf":
                text = await asyncio.to_thread(read_document_text, file_path, "pdf")
            else:
                data = await asyncio.to_thread(file_path.read_bytes)
                if fmt in ("md", "txt"):
                    text = data.decode("utf-8", errors="replace")
                else:
                    text = await asyncio.to_thread(extract_document_text, fmt, data)
        except PdfUnavailableError as e:
            return ToolResult(False, "", str(e), priority="high")
        except ValueError as e:
            return ToolResult(False, "", str(e), priority="high")
        except Exception as e:  # noqa: BLE001 — 读取异常转为工具失败回灌模型，不炸 run
            logger.warning("document_read 读取失败: %s", e)
            return ToolResult(False, "", f"文档读取失败: {e}", priority="high")
        try:
            limit = max(1000, min(50000, int(max_chars)))
        except (TypeError, ValueError):
            limit = 12000
        if len(text) > limit:
            text = text[:limit] + f"\n...（已截断，共 {len(text)} 字符）"
        return ToolResult(True, f"文档内容（{filename}）：\n{text}")

def _latest_draft(context: ToolContext) -> dict | None:
    """当前会话最近未完成草稿（续跑默认指向）。"""
    from agent import document_draft
    conversation_id = str(getattr(context, "conversation_id", "") or "")
    if not conversation_id:
        return None
    return document_draft.latest_draft_for_conversation(conversation_id)


def _draft_status_text(draft: dict) -> str:
    from agent import document_draft
    progress = document_draft.draft_progress(draft)
    lines = [
        f"草稿 {draft['id']}：{draft['title']}（格式：{draft['format']}，"
        f"已完成 {len(progress['completed'])}/{progress['total']} 节）"
    ]
    for idx, title in enumerate(progress["outline"], start=1):
        mark = "已完成" if idx in progress["completed"] else "待撰写"
        lines.append(f"{idx}. {title}（{mark}）")
    if progress["missing"]:
        lines.append("请继续用 document_draft_section 补写未完成章节，全部完成后调用 document_draft_finalize 合并落盘。")
    else:
        lines.append("章节已全部完成，请调用 document_draft_finalize 合并落盘。")
    return "\n".join(lines)


class DocumentDraftCreateTool(BaseTool):
    """创建长文档草稿（提纲 → 分节生成 → 合并落盘）。"""

    name = "document_draft_create"
    description = (
        "创建长文档草稿并保存提纲（适用于内容较长、需要分节撰写的文档）。"
        "传入 title、format 与有序章节标题列表 outline；返回 draft_id。"
        "随后用 document_draft_section 逐节写入正文（可跨轮续跑），"
        "全部完成后调用 document_draft_finalize 合并成正式文档。"
        "短文档可直接用 document_generate。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "文档标题"},
            "format": {
                "type": "string",
                "enum": list(ALLOWED_FORMATS),
                "description": "文档格式，默认 md；可选 txt / docx / pdf / xlsx / pptx",
            },
            "outline": {
                "type": "array",
                "items": {"type": "string"},
                "description": "有序章节标题列表（例如 [\"行程概览\", \"每日安排\", \"预算明细\"]）",
            },
        },
        "required": ["title", "outline"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=False, idempotent=False)

    async def execute(
        self,
        context: ToolContext,
        title: str,
        outline: list[str],
        format: str = "md",
    ) -> ToolResult:
        from agent import document_draft

        try:
            draft = await asyncio.to_thread(
                document_draft.create_draft,
                title=title,
                outline=outline,
                fmt=format or "md",
                conversation_id=str(getattr(context, "conversation_id", "") or ""),
                run_id=str(getattr(context, "agent_run_id", "") or ""),
            )
        except ValueError as e:
            return ToolResult(False, "", str(e), priority="high")
        except Exception as e:  # noqa: BLE001 — 草稿写入异常转为工具失败回灌模型
            logger.warning("document_draft_create 失败: %s", e)
            return ToolResult(False, "", f"创建草稿失败: {e}", priority="high")
        return ToolResult(
            True,
            f"草稿已创建：{draft['id']}\n{_draft_status_text(draft)}",
        )


class DocumentDraftSectionTool(BaseTool):
    """写入/覆盖长文档草稿的某一节（1-based），幂等可重试。"""

    name = "document_draft_section"
    description = (
        "向长文档草稿写入第 section_index 节正文（从 1 开始；重复写入同一节会覆盖，便于失败续跑）。"
        "draft_id 可省略（取当前会话最近未完成草稿）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "draft_id": {"type": "string", "description": "草稿 id（省略则取当前会话最近未完成草稿）"},
            "section_index": {"type": "integer", "description": "章节序号（从 1 开始，对应提纲顺序）"},
            "content": {"type": "string", "description": "该节完整正文（Markdown 或纯文本）"},
        },
        "required": ["section_index", "content"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=False, idempotent=True)

    async def execute(
        self,
        context: ToolContext,
        section_index: int,
        content: str,
        draft_id: str = "",
    ) -> ToolResult:
        from agent import document_draft

        target_id = (draft_id or "").strip()
        if not target_id:
            draft = await asyncio.to_thread(_latest_draft, context)
            if not draft:
                return ToolResult(
                    False, "",
                    "当前会话没有未完成草稿，请先调用 document_draft_create 创建提纲。",
                    priority="high",
                )
            target_id = str(draft["id"])
        try:
            draft = await asyncio.to_thread(
                document_draft.write_section, target_id, section_index, content,
            )
        except ValueError as e:
            return ToolResult(False, "", str(e), priority="high")
        except Exception as e:  # noqa: BLE001 — 草稿写入异常转为工具失败回灌模型
            logger.warning("document_draft_section 失败: %s", e)
            return ToolResult(False, "", f"写入章节失败: {e}", priority="high")
        return ToolResult(True, _draft_status_text(draft))


class DocumentDraftStatusTool(BaseTool):
    """查看长文档草稿进度（续跑时先查缺哪几节）。"""

    name = "document_draft_status"
    description = "查看长文档草稿的提纲与完成进度；draft_id 可省略（取当前会话最近未完成草稿）。"
    parameters = {
        "type": "object",
        "properties": {
            "draft_id": {"type": "string", "description": "草稿 id（省略则取当前会话最近未完成草稿）"},
        },
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=True, idempotent=True)

    async def execute(self, context: ToolContext, draft_id: str = "") -> ToolResult:
        from agent import document_draft

        target_id = (draft_id or "").strip()
        if not target_id:
            draft = await asyncio.to_thread(_latest_draft, context)
        else:
            draft = await asyncio.to_thread(document_draft.get_draft, target_id)
        if not draft:
            return ToolResult(False, "", "草稿不存在或已失效。", priority="high")
        return ToolResult(True, _draft_status_text(draft))


class DocumentDraftFinalizeTool(BaseTool):
    """合并草稿全部章节并落盘为正式文档交付物。"""

    name = "document_draft_finalize"
    description = (
        "把长文档草稿的全部章节按提纲顺序合并，写入受控目录并返回正式文档交付物。"
        "存在未完成章节时会失败并列出缺失章节（草稿保留，可继续补写后重试）。"
        "draft_id 可省略（取当前会话最近未完成草稿）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "draft_id": {"type": "string", "description": "草稿 id（省略则取当前会话最近未完成草稿）"},
        },
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, cacheable=False, idempotent=False)

    async def execute(self, context: ToolContext, draft_id: str = "") -> ToolResult:
        from agent import document_draft

        target_id = (draft_id or "").strip()
        if not target_id:
            draft = await asyncio.to_thread(_latest_draft, context)
            if not draft:
                return ToolResult(
                    False, "",
                    "当前会话没有未完成草稿，请先调用 document_draft_create 创建提纲。",
                    priority="high",
                )
            target_id = str(draft["id"])
        draft = await asyncio.to_thread(document_draft.get_draft, target_id)
        if not draft:
            return ToolResult(False, "", f"草稿不存在或已失效: {target_id}", priority="high")
        try:
            merged = await asyncio.to_thread(document_draft.merge_draft, draft)
        except ValueError as e:
            return ToolResult(False, "", str(e), priority="high")
        try:
            meta = await asyncio.to_thread(
                save_document,
                title=str(draft.get("title") or "文档"),
                content=merged,
                fmt=str(draft.get("format") or "md"),
            )
        except PdfUnavailableError as e:
            return ToolResult(False, "", str(e), priority="high")
        except ValueError as e:
            return ToolResult(False, "", str(e), priority="high")
        except Exception as e:  # noqa: BLE001 — 存储异常转为工具失败回灌模型，不炸 run
            logger.warning("document_draft_finalize 写入失败: %s", e)
            return ToolResult(False, "", f"文档写入失败: {e}", priority="high")
        await asyncio.to_thread(_record_index, context, meta)
        await asyncio.to_thread(document_draft.delete_draft, target_id)
        artifact = public_artifact(meta)
        size_kb = artifact["size_bytes"] / 1024.0
        output = (
            f"长文档已合并生成：{artifact['filename']}\n"
            f"格式：{artifact['format']} · 大小：{size_kb:.1f} KB · 标题：{artifact['title']}\n"
            "界面会在回复下方展示下载卡片。请简要说明文档内容要点，并告知用户可点击下方卡片下载；"
            "不要在回复中输出内部 API 路径或下载链接。"
        )
        return ToolResult(True, output, artifact=artifact)


