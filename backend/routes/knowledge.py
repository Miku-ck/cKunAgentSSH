"""知识库文档路由 —— CRUD / 四条来源入库 / 检索预览 / 统计。

读路径的可见性裁剪一律走 `knowledge.acl.visible_docs_clause` 在 SQL 层做：后过滤会把
不可见的高分片先排进 top_k 再删掉，top_k 实际缩水、RRF 名次失真（见 acl.py 纪律一）。

写路径只调 knowledge.ingest / knowledge.store，本文件不自己解析、不自己切片。
embedding BLOB 不出后端，一律以 `has_embedding` / `has_embedding_count` 布尔呈现。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

import database as db
from knowledge import acl, embed as kb_embed, ingest, store
from knowledge.parsers import _TEXT_EXTS
from knowledge.worker import get_global_kb_worker

logger = logging.getLogger(__name__)

router = APIRouter()

_CONTEXT_SNIPPET_CHARS = 800


# ── 请求体 ──


class DocCreateRequest(BaseModel):
    title: str = Field("", max_length=200)
    content: str
    visibility: str = "global"
    author_role_id: Optional[str] = None
    # 「创建副本」用：显式要求落第二篇，跳过同内容去重（去重口径防的是重复导入，
    # 不是用户明确的复制动作）。只有前端副本动作会传 True。
    allow_duplicate: bool = False


class DocPatchRequest(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    content: Optional[str] = None
    summary: Optional[str] = Field(None, max_length=2000)
    visibility: Optional[str] = None
    author_role_id: Optional[str] = None


class DocFromUrlRequest(BaseModel):
    url: str
    visibility: str = "global"
    author_role_id: Optional[str] = None


class DocFromSessionRequest(BaseModel):
    conversation_id: str
    visibility: str = "global"
    author_role_id: Optional[str] = None


# ── 读侧 SQL（列表 / 详情 / 统计 / 上下文）──


def _acl(role_id: "Optional[str]") -> "tuple[str, tuple]":
    scope = acl.load_role_scope(role_id) if role_id else acl.SCOPE_ALL
    return acl.visible_docs_clause(role_id, scope, table_alias="d")


def _list_docs(role_id, source_type, status, q, limit, offset) -> "tuple[list[dict], int]":
    clause, acl_params = _acl(role_id)
    conds = [clause]
    params: list = list(acl_params)
    if source_type:
        conds.append("d.source_type = ?")
        params.append(source_type)
    if status:
        conds.append("d.status = ?")
        params.append(status)
    if q:
        conds.append("(d.title LIKE ? OR d.content LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    where = " AND ".join(conds)
    conn = db._get_conn()
    try:
        total = conn.execute(
            f"SELECT COUNT(*) FROM kb_documents d WHERE {where}", params
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT d.id, d.title, d.source_type, d.source_ref, d.mime, d.lang, "
            "d.byte_size, d.content_hash, d.chunk_count, d.status, d.error, "
            "d.visibility, d.author_role_id, r.name AS author_role_name, "
            "d.created_by, d.summary, d.created_at, d.updated_at, "
            "COALESCE(e.n, 0) AS has_embedding_count "
            "FROM kb_documents d "
            "LEFT JOIN kb_roles r ON r.id = d.author_role_id "
            "LEFT JOIN (SELECT doc_id, COUNT(*) AS n FROM kb_chunks "
            "WHERE embedding IS NOT NULL GROUP BY doc_id) e ON e.doc_id = d.id "
            f"WHERE {where} "
            "ORDER BY d.updated_at DESC, d.id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows], int(total)
    finally:
        conn.close()


def _doc_detail(doc_id: str) -> "Optional[dict]":
    conn = db._get_conn()
    try:
        row = conn.execute(
            "SELECT d.id, d.title, d.source_type, d.source_ref, d.status, d.error, "
            "d.visibility, d.author_role_id, r.name AS author_role_name, d.content, "
            "d.content_hash, d.chunk_count, d.summary, d.created_at, d.updated_at "
            "FROM kb_documents d LEFT JOIN kb_roles r ON r.id = d.author_role_id "
            "WHERE d.id = ?",
            (doc_id,),
        ).fetchone()
        if not row:
            return None
        detail = dict(row)
        detail["has_embedding_count"] = int(conn.execute(
            "SELECT COUNT(*) FROM kb_chunks WHERE doc_id = ? AND embedding IS NOT NULL",
            (doc_id,),
        ).fetchone()[0])
        return detail
    finally:
        conn.close()


def _detail_or_404(doc_id: str) -> dict:
    detail = _doc_detail(doc_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return detail


async def _fail_if_unusable(doc: dict) -> None:
    """入库结果是 failed 时清掉孤儿行并回 422，把可读原因交给调用方。

    failed 文档在列表与详情里都不满足可见性条件，留着只会变成删不掉的不可达行；
    错误原因原样作为 422 detail 返回，前端导入对话框按失败项展示。
    """
    if doc.get("status") != "failed":
        return
    reason = (doc.get("error") or "").strip() or "解析失败，未产出可检索内容"
    doc_id = doc.get("id")
    if doc_id:
        await asyncio.to_thread(ingest.discard_document, doc_id)
    raise HTTPException(status_code=422, detail=reason)


def _doc_visible(doc_id: str, role_id: "Optional[str]") -> bool:
    """文档是否在该角色可见范围内。详情与切片上下文必须与列表同一口径 —— 正文全文比
    标题更能泄露内容，不可见的文档一律按「不存在」回 404。
    """
    clause, params = _acl(role_id)
    conn = db._get_conn()
    try:
        row = conn.execute(
            f"SELECT 1 FROM kb_documents d WHERE d.id = ? AND {clause}", (doc_id, *params)
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def _kb_stats(role_id: "Optional[str]") -> dict:
    clause, params = _acl(role_id)
    conn = db._get_conn()
    try:
        doc_count = int(conn.execute(
            f"SELECT COUNT(*) FROM kb_documents d WHERE {clause}", params
        ).fetchone()[0])
        row = conn.execute(
            "SELECT COUNT(*) AS n, "
            "SUM(CASE WHEN c.embedding IS NOT NULL THEN 1 ELSE 0 END) AS e "
            "FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE {clause}",
            params,
        ).fetchone()
        entity_count = int(conn.execute(
            "SELECT COUNT(DISTINCT m.entity_id) FROM kb_mentions m "
            "JOIN kb_chunks c ON c.id = m.chunk_id "
            "JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE {clause}",
            params,
        ).fetchone()[0])
        relation_count = int(conn.execute(
            "SELECT COUNT(DISTINCT e.relation_id) FROM kb_relation_evidence e "
            "JOIN kb_chunks c ON c.id = e.chunk_id "
            "JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE {clause}",
            params,
        ).fetchone()[0])
        job_count = int(conn.execute("SELECT COUNT(*) FROM kb_jobs").fetchone()[0])
    finally:
        conn.close()
    return {
        "doc_count": doc_count,
        "chunk_count": int(row["n"] or 0),
        "entity_count": entity_count,
        "relation_count": relation_count,
        "embedded_count": int(row["e"] or 0),
        "job_count": job_count,
    }


def _chunk_context(doc_id: str, chunk_id: str) -> "Optional[dict]":
    doc = store.get_document(doc_id)
    if not doc:
        return None
    conn = db._get_conn()
    try:
        row = conn.execute(
            "SELECT id, heading, char_start, char_end, content FROM kb_chunks "
            "WHERE id = ? AND doc_id = ?",
            (chunk_id, doc_id),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    raw = doc.get("content") or ""
    start, end = int(row["char_start"] or 0), int(row["char_end"] or 0)
    # 偏移是从原文切出来的锚点；原文被改过就退回切片自带的正文，总比给一段错位的文本强。
    snippet = raw[start:end] if 0 <= start < end <= len(raw) else (row["content"] or "")
    return {
        "chunk_id": row["id"],
        "heading": row["heading"] or "",
        "char_start": start,
        "char_end": end,
        "snippet": snippet[:_CONTEXT_SNIPPET_CHARS],
    }


def _hit_fields(hit) -> dict:
    def _f(name: str, default=None):
        return hit.get(name, default) if isinstance(hit, dict) else getattr(hit, name, default)

    return {
        "chunk_id": _f("chunk_id", ""),
        "doc_id": _f("doc_id", ""),
        "doc_title": "",
        "heading": _f("heading", ""),
        "char_start": int(_f("char_start", 0) or 0),
        "char_end": int(_f("char_end", 0) or 0),
        "snippet": (_f("content", "") or "")[:_CONTEXT_SNIPPET_CHARS],
        "score": float(_f("score", 0.0) or 0.0),
        "via": _f("via", "fts"),
        "has_embedding": False,
    }


def _hit_rows(hits) -> "list[dict]":
    """KHit → 前端契约行：补 doc_title / snippet / has_embedding。

    检索融合层只回溯源锚（chunk_id / 偏移 / via），标题与「有没有向量」是渲染层要
    的字段，在这一层一次批量补齐，不让前端为每条命中再打一次详情接口。
    """
    rows = [_hit_fields(h) for h in hits or []]
    ids = [r["chunk_id"] for r in rows if r["chunk_id"]]
    if not ids:
        return rows
    placeholders = ",".join("?" * len(ids))
    conn = db._get_conn()
    try:
        meta = {
            r["cid"]: (r["title"] or "", bool(r["emb"]))
            for r in conn.execute(
                "SELECT c.id AS cid, d.title AS title, "
                "c.embedding IS NOT NULL AS emb FROM kb_chunks c "
                "JOIN kb_documents d ON d.id = c.doc_id "
                f"WHERE c.id IN ({placeholders})",
                ids,
            ).fetchall()
        }
    finally:
        conn.close()
    for r in rows:
        title, has_emb = meta.get(r["chunk_id"], ("", False))
        r["doc_title"] = title
        r["has_embedding"] = has_emb
    return rows


def _kick_worker() -> None:
    """入库/投 job 之后懒启动消费者；没数据时它本来就该是零开销。"""
    get_global_kb_worker().ensure_started()


# ── 文档 ──


@router.get("/knowledge/docs")
async def list_knowledge_docs(
    role_id: Optional[str] = None,
    source_type: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    items, total = await asyncio.to_thread(
        _list_docs, role_id, source_type, status, q, limit, offset)
    return {"items": items, "total": total}


@router.post("/knowledge/docs")
async def create_knowledge_doc(req: DocCreateRequest):
    try:
        doc = await ingest.ingest_manual(
            title=req.title, content=req.content,
            visibility=req.visibility, author_role_id=req.author_role_id,
            allow_duplicate=req.allow_duplicate,
        )
    except ingest.IngestError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _fail_if_unusable(doc)
    _kick_worker()
    return _detail_or_404(doc["id"])


@router.post("/knowledge/docs/upload")
async def upload_knowledge_doc(
    file: UploadFile = File(...),
    visibility: str = Form("global"),
    author_role_id: str = Form(""),
):
    safe_name = ingest.safe_filename(file.filename or "unnamed")
    suffix = Path(safe_name).suffix.lower()
    content_type = (file.content_type or "").lower()
    is_text = suffix in _TEXT_EXTS or content_type.startswith("text/")
    cap = ingest.MAX_TEXT_BYTES if is_text else ingest.MAX_BINARY_BYTES
    # 带上限读（cap+1）再判超限：全量读进来才检查等于先占用超出上限的内存。
    data = await file.read(cap + 1)
    if len(data) > cap:
        raise HTTPException(
            status_code=413, detail=f"文件超过 {cap // 1024 // 1024}MB 上限")
    if not data:
        raise HTTPException(status_code=400, detail="文件内容为空")

    try:
        doc = await ingest.ingest_upload(
            filename=safe_name, mime=content_type, data=data,
            visibility=visibility, author_role_id=author_role_id or None,
        )
    except ingest.IngestError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _fail_if_unusable(doc)
    _kick_worker()
    return _detail_or_404(doc["id"])


@router.post("/knowledge/docs/from-url")
async def create_knowledge_doc_from_url(req: DocFromUrlRequest):
    try:
        doc = await ingest.ingest_from_url(
            url=req.url, visibility=req.visibility, author_role_id=req.author_role_id)
    except ingest.IngestError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _fail_if_unusable(doc)
    _kick_worker()
    return _detail_or_404(doc["id"])


@router.post("/knowledge/docs/from-session")
async def create_knowledge_doc_from_session(req: DocFromSessionRequest):
    try:
        doc = await ingest.ingest_from_session(
            conversation_id=req.conversation_id,
            visibility=req.visibility, author_role_id=req.author_role_id,
        )
    except ingest.IngestError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _fail_if_unusable(doc)
    _kick_worker()
    return _detail_or_404(doc["id"])


@router.get("/knowledge/docs/{doc_id}")
async def get_knowledge_doc(doc_id: str, role_id: Optional[str] = None):
    if not await asyncio.to_thread(_doc_visible, doc_id, role_id):
        raise HTTPException(status_code=404, detail="文档不存在")
    return _detail_or_404(doc_id)


@router.patch("/knowledge/docs/{doc_id}")
async def patch_knowledge_doc(doc_id: str, req: DocPatchRequest):
    doc = await asyncio.to_thread(store.get_document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    fields: dict = {}
    if req.title is not None:
        fields["title"] = req.title.strip() or "未命名文档"
    if req.summary is not None:
        # 摘要只是头部导读：单行纯文本，去空白即可（空串 = 清除）
        fields["summary"] = req.summary.strip()
    if req.visibility is not None:
        fields["visibility"] = req.visibility
    if req.author_role_id is not None:
        fields["author_role_id"] = req.author_role_id or None
    if req.content is not None:
        if not req.content.strip():
            raise HTTPException(status_code=400, detail="正文不能为空")
        fields["content"] = req.content
        fields["content_hash"] = ingest.content_hash(req.content)
    if fields:
        await asyncio.to_thread(store.update_document, doc_id, **fields)
    if req.content is not None:
        # 改正文 = 旧切片与旧向量整体作废，必须重切
        await asyncio.to_thread(ingest.rechunk_document, doc_id)
        _kick_worker()
    return _detail_or_404(doc_id)


@router.delete("/knowledge/docs/{doc_id}")
async def delete_knowledge_doc(doc_id: str):
    if not await asyncio.to_thread(ingest.discard_document, doc_id):
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"deleted": True, "id": doc_id}


@router.post("/knowledge/docs/{doc_id}/reindex")
async def reindex_knowledge_doc(doc_id: str):
    doc = await asyncio.to_thread(store.get_document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    await asyncio.to_thread(store.enqueue_job, "reindex", doc_id, {"doc_id": doc_id})
    _kick_worker()
    return _detail_or_404(doc_id)


@router.get("/knowledge/docs/{doc_id}/context")
async def knowledge_doc_context(doc_id: str, chunk_id: str = Query(...),
                                role_id: Optional[str] = None):
    if not await asyncio.to_thread(_doc_visible, doc_id, role_id):
        raise HTTPException(status_code=404, detail="切片不存在或不属于该文档")
    ctx = await asyncio.to_thread(_chunk_context, doc_id, chunk_id)
    if ctx is None:
        raise HTTPException(status_code=404, detail="切片不存在或不属于该文档")
    return ctx


# ── 检索预览 / 统计 ──


@router.get("/knowledge/search")
async def search_knowledge(
    q: str = Query(..., min_length=1),
    role_id: Optional[str] = None,
    limit: int = Query(10, ge=1, le=500),
):
    try:
        from knowledge.retrieve import search as kb_search
    except ImportError as e:
        # 检索融合（RRF + 图谱扩展）属 P4；缺席时诚实报未就绪，不在此处另起一套打分。
        logger.warning("knowledge.retrieve 未就绪，检索预览不可用: %s", e)
        raise HTTPException(
            status_code=503, detail="知识库检索融合模块尚未就绪（knowledge.retrieve）") from e
    # 预览要看清「哪一路召回」，向量路必须真的带着客户端进去（默认 None 会让 vec 路恒空）。
    embed_client = await asyncio.to_thread(kb_embed.resolve_embed_client)
    hits = await kb_search(q, role_id=role_id or "", top_k=limit, embed_client=embed_client)
    return {"hits": await asyncio.to_thread(_hit_rows, hits)}


@router.get("/knowledge/stats")
async def knowledge_stats(role_id: Optional[str] = None):
    return await asyncio.to_thread(_kb_stats, role_id)
