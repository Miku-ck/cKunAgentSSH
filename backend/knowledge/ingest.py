"""知识库入库管线 —— 四条来源路径（手动 / 上传 / 会话 / 网页）收敛到同一段
「解析 → 切片 → 落库 → 投 job」。

三条硬口径：
1. 绝不静默产出空文档 —— 依赖缺失、解析失败、切不出片，一律 status='failed' 且
   error 是可以直接展示给用户的中文原因。
2. 截断必须诚实上报 —— 片数超上限时 status='ready' 但 error='已截断'。
3. 向量化是异步 job：入库只保证「切片 + FTS 立即可检」，向量由 worker 补。

依赖方向：agent.memory.* / agent.cost_tracker / db/*，外加中立的 netconfig（脱敏与
HTTP 出口）与 url_guard（SSRF 守卫）。禁止 agent.tools.* / bot.* / routes.*。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
from pathlib import Path

from db import _conn as _conn_mod

from . import store
from .chunker import chunk_document
from .parsers import ParseError, parse_document

logger = logging.getLogger(__name__)

SOURCE_MANUAL = "manual"
SOURCE_UPLOAD = "upload"
SOURCE_SESSION = "session"
SOURCE_URL = "url"

# 同步切片阈值：超过这个字数就把切片交给 chunk job，别让一次请求把事件循环占住。
SYNC_CHUNK_CHARS = 200_000

MAX_TEXT_BYTES = 10 * 1024 * 1024
MAX_BINARY_BYTES = 20 * 1024 * 1024
MAX_URL_BYTES = 10 * 1024 * 1024

_TOOL_RESULT_CHARS = 400
_FETCH_TIMEOUT = 30.0
_FETCH_CHUNK = 65536
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_FETCH_HEADERS = {
    "User-Agent": "cKunAgent/1.0 (knowledge-ingest)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

_CRED_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key)\s*[:=]\s*[^\s,;&\"']+"
)
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)


class IngestError(ValueError):
    """入库前置校验失败（调用方转 4xx）：空正文、SSRF 拦截、页面超限等。"""


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _byte_size(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


def uploads_root() -> Path:
    """上传件根目录：与数据库同目录（跨重装稳定）。

    刻意不复用 routes/chat.py 的 uploads/<conv_id>/ —— 那里的生命周期绑会话删除，
    知识文档的原件不该随会话一起消失。
    """
    return Path(_conn_mod._db_path).parent / "kb_uploads"


def safe_filename(raw: str) -> str:
    """与 routes/chat.py 的上传通道同一条消毒规则（去路径、取末段、截 120）。"""
    return (raw or "").replace("\\", "/").split("/")[-1][:120].strip() or "unnamed"


def redact(text: str) -> str:
    """入库前的脱敏：URL userinfo + 凭据键值对 + PEM 私钥块。"""
    from netconfig import redact_urls_in_text

    out = redact_urls_in_text(text or "")
    out = _PEM_RE.sub("[已脱敏：私钥]", out)
    return _CRED_RE.sub(lambda m: f"{m.group(1)}=***", out)


def _chunk_rows(chunks) -> "list[dict]":
    return [
        {
            "ord": c.ord,
            "heading": c.heading,
            "content": c.content,
            "char_start": c.char_start,
            "char_end": c.char_end,
            "token_est": c.token_est,
        }
        for c in chunks
    ]


def chunk_into_document(doc_id: str, text: str) -> int:
    """把 text 切成片落库并更新文档状态，返回片数。

    切不出片 = 这篇知识没有可检索内容，按失败上报，而不是留一篇「ready 的空文档」。
    """
    chunks, truncated = chunk_document(text)
    if not chunks:
        store.mark_document_status(doc_id, "failed", "解析结果为空，未切出任何切片")
        return 0
    store.replace_chunks(doc_id, _chunk_rows(chunks))
    store.mark_document_status(doc_id, "ready", "已截断" if truncated else "")
    if truncated:
        logger.warning("文档 %s 切片数超过上限，尾部内容未入库", doc_id)
    store.enqueue_job("embed", doc_id, {"doc_id": doc_id})
    # 图谱抽取与向量化并列：两者都是切片的后继阶段，谁先跑完都不依赖对方。
    # 放在这个汇聚点 = 首次入库 / 改正文 / chunk job / reindex 四条链路只写一处；
    # 缺模型时 extract  job 会明确失败并留 last_error，候选停在 pending 等补配后重放。
    store.enqueue_job("extract", doc_id, {"doc_id": doc_id})
    return len(chunks)


def rechunk_document(doc_id: str) -> int:
    """按库里现存正文重新切片（PATCH 改正文 / reindex / chunk job 共用）。"""
    doc = store.get_document(doc_id)
    if not doc:
        raise IngestError("文档不存在")
    return chunk_into_document(doc_id, doc.get("content") or "")


async def _finish(doc_id: str, text: str) -> dict:
    """够小就同步切片，太大就投 chunk job；返回文档行。"""
    if len(text) > SYNC_CHUNK_CHARS:
        store.enqueue_job("chunk", doc_id, {"doc_id": doc_id}, priority=4)
    else:
        await asyncio.to_thread(chunk_into_document, doc_id, text)
    return await asyncio.to_thread(store.get_document, doc_id) or {}


async def _create_doc(**fields) -> str:
    return await asyncio.to_thread(store.create_document, **fields)


def _dedup_existing(text: str, visibility: str,
                    author_role_id: "str | None") -> "dict | None":
    """同内容已入库时的去重：可见性/作者一致就直接复用那篇，不再重复切片与向量化。

    可见性或作者不同则显式拒绝 —— 悄悄按新参数建第二篇，等于同一份内容出现两个可见范围，
    用户改其中一篇时另一篇不会跟着变，比重复更难查。
    """
    existing = store.find_document_by_hash(content_hash(text))
    if not existing:
        return None
    if (existing.get("visibility") or "global") != visibility or \
            (existing.get("author_role_id") or None) != (author_role_id or None):
        raise IngestError(
            f"相同内容已作为文档「{existing.get('title') or existing['id']}」入库，"
            "但可见性或作者角色不同；请先调整那篇，或换一份内容"
        )
    return existing


def discard_document(doc_id: str) -> bool:
    """删文档行并清掉 kb_uploads/<doc_id>/ 原件目录。

    原件目录只属于这一篇文档；行没了目录还留着就是磁盘上的孤儿，所以一并清。
    """
    removed = store.delete_document(doc_id)
    if removed:
        shutil.rmtree(uploads_root() / doc_id, ignore_errors=True)
    return removed


def _dedup_after_create(doc_id: str, text: str, visibility: str,
                        author_role_id: "str | None") -> "dict | None":
    """先建行再解析的路径（上传 / 抓取）：撞到同内容时把自己刚建的行与原件清掉。

    必须在 update_document 写 content_hash 之前调用 —— 否则 find_document_by_hash
    会把刚建的这行当成「已入库的那篇」，去重把自己判成重复。
    """
    try:
        dup = _dedup_existing(text, visibility, author_role_id)
    except IngestError:
        discard_document(doc_id)
        raise
    if dup:
        discard_document(doc_id)
    return dup


# ── 手动录入 ──


async def ingest_manual(
    *, title: str, content: str, visibility: str = "global",
    author_role_id: "str | None" = None,
    allow_duplicate: bool = False,
) -> dict:
    text = content or ""
    if not text.strip():
        raise IngestError("正文不能为空")
    # 同内容去重防的是「重复导入」；allow_duplicate=True 是显式创建副本，用户就是要两篇。
    dup = None if allow_duplicate else _dedup_existing(text, visibility, author_role_id)
    if dup:
        return dup
    doc_id = await _create_doc(
        source_type=SOURCE_MANUAL,
        title=(title or "").strip() or "未命名文档",
        mime="text/markdown",
        byte_size=_byte_size(text),
        content_hash=content_hash(text),
        content=text,
        status="pending",
        visibility=visibility,
        author_role_id=author_role_id or None,
    )
    return await _finish(doc_id, text)


# ── 文件导入 ──


async def ingest_upload(
    *, filename: str, mime: str, data: bytes,
    visibility: str = "global", author_role_id: "str | None" = None,
) -> dict:
    """先落盘原件再解析：解析失败时文档行仍在，error 直接可读（不静默丢一次导入）。"""
    safe_name = safe_filename(filename)
    doc_id = await _create_doc(
        source_type=SOURCE_UPLOAD,
        title=safe_name,
        source_ref=safe_name,
        mime=mime or "application/octet-stream",
        byte_size=len(data),
        status="pending",
        visibility=visibility,
        author_role_id=author_role_id or None,
    )
    dest_dir = uploads_root() / doc_id
    await asyncio.to_thread(dest_dir.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread((dest_dir / safe_name).write_bytes, data)

    try:
        text = await asyncio.to_thread(parse_document, data, safe_name, mime or "")
    except ParseError as e:
        await asyncio.to_thread(store.mark_document_status, doc_id, "failed", str(e))
        return await asyncio.to_thread(store.get_document, doc_id) or {}
    dup = await asyncio.to_thread(
        _dedup_after_create, doc_id, text, visibility, author_role_id)
    if dup:
        return dup
    await asyncio.to_thread(
        store.update_document, doc_id, content=text, content_hash=content_hash(text)
    )
    return await _finish(doc_id, text)


# ── 会话抽取（确定性，无 LLM）──


def _trace_tool_names(raw) -> "list[str]":
    """messages.agent_trace 里只取工具名序列 —— 轨迹里的 args/reasoning 不进知识。"""
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError):
        return []
    calls = data.get("toolCalls") if isinstance(data, dict) else None
    if not isinstance(calls, list):
        return []
    return [str(c["tool"]) for c in calls if isinstance(c, dict) and c.get("tool")]


def _build_session_text(conversation_id: str) -> "tuple[str, str]":
    """按钉死的取数规则把一次会话拼成 Markdown，返回 (正文, 标题)。

    reasoning 一律不取（思考过程入库会变成「知识」）；agent_runs 只取 completed 的
    task / context_summary；tool_calls 只取 success=1 的调用，失败调用是噪声。
    """
    conn = _conn_mod._get_conn()
    try:
        title_row = conn.execute(
            "SELECT title FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        msgs = conn.execute(
            "SELECT role, content, agent_trace FROM messages "
            "WHERE conversation_id = ? AND role IN ('user','assistant') "
            "ORDER BY created_at, id",
            (conversation_id,),
        ).fetchall()
        runs = conn.execute(
            "SELECT id, task, context_summary FROM agent_runs "
            "WHERE conversation_id = ? AND status = 'completed' ORDER BY started_at, id",
            (conversation_id,),
        ).fetchall()
        calls = conn.execute(
            "SELECT tc.tool_name AS tool_name, tc.arguments AS arguments, "
            "tc.result AS result FROM tool_calls tc "
            "JOIN agent_runs r ON r.id = tc.agent_run_id "
            "WHERE r.conversation_id = ? AND tc.success = 1 ORDER BY tc.created_at, tc.id",
            (conversation_id,),
        ).fetchall()
    finally:
        conn.close()

    title = (title_row["title"] if title_row else "") or f"会话 {conversation_id[:8]}"
    parts: list[str] = []

    if msgs:
        parts.append("## 对话")
        for m in msgs:
            body = (m["content"] or "").strip()
            if body:
                parts.append(f"### {'用户' if m['role'] == 'user' else '助手'}\n\n{body}")
            names = _trace_tool_names(m["agent_trace"])
            if names:
                parts.append(f"工具序列：{' → '.join(names)}")
        parts.append("")

    if runs:
        parts.append("## 任务")
        for r in runs:
            task = (r["task"] or "").strip()
            summary = (r["context_summary"] or "").strip()
            if task:
                parts.append(f"- 任务：{task}")
            if summary:
                parts.append(f"  摘要：{summary}")
        parts.append("")

    if calls:
        parts.append("## 工具调用")
        for c in calls:
            args = (c["arguments"] or "").strip()
            result = (c["result"] or "").strip()[:_TOOL_RESULT_CHARS]
            parts.append(f"- `{c['tool_name']}`({args}) → {result}")
        parts.append("")

    # 标题行不参与「有没有内容」的判定：只抽到一个空会话不该入库一篇只有标题的知识。
    if not parts:
        return "", title
    return redact(f"# 会话抽取：{title}\n\n" + "\n".join(parts).strip()), title


async def ingest_from_session(
    *, conversation_id: str, visibility: str = "global",
    author_role_id: "str | None" = None,
) -> dict:
    cid = (conversation_id or "").strip()
    if not cid:
        raise IngestError("conversation_id 不能为空")
    text, title = await asyncio.to_thread(_build_session_text, cid)
    if not text.strip():
        raise IngestError("该会话没有可抽取的内容（无对话消息、无已完成任务、无成功工具调用）")
    dup = _dedup_existing(text, visibility, author_role_id)
    if dup:
        return dup
    doc_id = await _create_doc(
        source_type=SOURCE_SESSION,
        title=title,
        source_ref=cid,
        mime="text/markdown",
        byte_size=_byte_size(text),
        content_hash=content_hash(text),
        content=text,
        status="pending",
        visibility=visibility,
        author_role_id=author_role_id or None,
    )
    return await _finish(doc_id, text)


# ── 网页抓取 ──


async def _fetch_url_text(url: str) -> "tuple[str, str]":
    """逐跳校验 + 封顶流式读 + 正文抽取，返回 (正文, 最终 URL)。

    url_guard 局部导入：它是抓取路径的专属依赖，放到模块导入期会让整条入库管线
    （含离线上传）绑上 SSRF 守卫的加载结果。
    """
    import netconfig
    from url_guard import UnsafeUrlError, follow_redirects

    body = b""
    encoding = "utf-8"
    ctype = ""
    client = netconfig.new_client(default_timeout=_FETCH_TIMEOUT)
    try:
        async def _fetch(u: str) -> str:
            nonlocal body, encoding, ctype
            async with client.stream("GET", u, headers=_FETCH_HEADERS) as resp:
                if resp.status_code in _REDIRECT_STATUSES:
                    return resp.headers.get("location", "")
                resp.raise_for_status()
                encoding = resp.encoding or "utf-8"
                ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                chunks: list[bytes] = []
                total = 0
                async for piece in resp.aiter_bytes(_FETCH_CHUNK):
                    total += len(piece)
                    if total > MAX_URL_BYTES:
                        raise IngestError(
                            f"页面超过 {MAX_URL_BYTES // 1024 // 1024}MB 上限")
                    chunks.append(piece)
                body = b"".join(chunks)
            return ""

        final_url = await follow_redirects(url, _fetch)
    except UnsafeUrlError as e:
        raise IngestError(str(e)) from e
    finally:
        await client.aclose()

    # 抓取场景以服务端 Content-Type 为准（URL 路径带 .php/.aspx 时扩展名是噪声），
    # 因此不传 filename，只让 mime 决定解析器。
    if encoding and encoding.lower().replace("-", "") not in ("utf8", ""):
        try:
            body = body.decode(encoding, "replace").encode("utf-8")
        except (LookupError, UnicodeError) as e:
            logger.debug("页面声明的编码 %s 不可用，按 utf-8 处理: %s", encoding, e)
    return await asyncio.to_thread(parse_document, body, "", ctype or "text/html"), final_url


async def ingest_from_url(
    *, url: str, visibility: str = "global", author_role_id: "str | None" = None,
) -> dict:
    raw_url = (url or "").strip()
    if not raw_url:
        raise IngestError("URL 不能为空")

    from url_guard import UnsafeUrlError, assert_safe_url

    try:
        await assert_safe_url(raw_url)
    except UnsafeUrlError as e:
        raise IngestError(str(e)) from e

    safe_url = redact(raw_url)
    doc_id = await _create_doc(
        source_type=SOURCE_URL,
        title=safe_url,
        source_ref=safe_url,
        mime="text/html",
        status="pending",
        visibility=visibility,
        author_role_id=author_role_id or None,
    )
    try:
        text, final_url = await _fetch_url_text(raw_url)
    except IngestError as e:
        await asyncio.to_thread(store.mark_document_status, doc_id, "failed", redact(str(e)))
        return await asyncio.to_thread(store.get_document, doc_id) or {}
    except ParseError as e:
        await asyncio.to_thread(store.mark_document_status, doc_id, "failed", str(e))
        return await asyncio.to_thread(store.get_document, doc_id) or {}
    except Exception as e:
        logger.warning("知识库抓取 %s 失败: %s", safe_url, redact(str(e)))
        await asyncio.to_thread(
            store.mark_document_status, doc_id, "failed", f"抓取失败：{redact(str(e))}")
        return await asyncio.to_thread(store.get_document, doc_id) or {}

    dup = await asyncio.to_thread(
        _dedup_after_create, doc_id, text, visibility, author_role_id)
    if dup:
        return dup

    await asyncio.to_thread(
        store.update_document, doc_id,
        content=text, content_hash=content_hash(text), byte_size=_byte_size(text),
        source_ref=redact(final_url),
    )
    return await _finish(doc_id, text)
