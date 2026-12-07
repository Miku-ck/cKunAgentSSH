"""知识库组织结构路由 —— 文件夹 / 文档归属 / 画布。

与 `routes/knowledge.py` 的分工：那边是文档 CRUD 与入库，本文件只管「怎么摆」。
三个事实写在这里，路由层别越界：

1. **文件夹里的文档计数按角色可见性在 SQL 层裁剪**（`knowledge.acl` 纪律一：
   后过滤会让计数与列表对不上）。文件夹本身与画布是工作区级的组织结构，
   不带可见性 —— 它们不含正文，计数也只数当前角色看得见的文档。
2. **画布不参与切片 / 向量 / 检索**：卡片是自由文本，进召回会把没验证过的
   随手记当成知识。本文件只存画布，不投任何 job。
3. 存储在 `db/knowledge_org.py`（同步函数），这里一律 `asyncio.to_thread` 包一层。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import database as db
from db import knowledge_org as org
from knowledge import acl

logger = logging.getLogger(__name__)

router = APIRouter()


# ── 请求体 ──


class FolderCreateRequest(BaseModel):
    name: str = Field("", max_length=200)


class FolderPatchRequest(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    open: Optional[bool] = None


class DocFolderRequest(BaseModel):
    """folder_id 为 null 表示移回顶层。"""

    folder_id: Optional[str] = None


class CanvasCreateRequest(BaseModel):
    title: str = Field("", max_length=200)
    folder_id: Optional[str] = None
    nodes: Optional[list] = None


class CanvasPatchRequest(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    folder_id: Optional[str] = None
    nodes: Optional[list] = None
    # 显式区分「没传 folder_id」与「传了 null（移回顶层）」
    move_to_top: bool = False


# ── 读侧 ──


def _folder_rows(role_id: Optional[str]) -> list[dict]:
    """文件夹 + 当前角色可见的文档数 / 画布数（一次 SQL 拿齐）。"""
    org.prune_orphan_doc_links()
    folders = org.list_folders()
    scope = acl.load_role_scope(role_id) if role_id else acl.SCOPE_ALL
    clause, acl_params = acl.visible_docs_clause(role_id, scope, table_alias="d")
    conn = db._get_conn()
    try:
        doc_counts = {
            r["folder_id"]: int(r["n"])
            for r in conn.execute(
                "SELECT df.folder_id AS folder_id, COUNT(*) AS n"
                " FROM kb_doc_folders df JOIN kb_documents d ON d.id = df.doc_id"
                f" WHERE {clause} GROUP BY df.folder_id",
                acl_params,
            ).fetchall()
        }
        canvas_counts = {
            r["folder_id"]: int(r["n"])
            for r in conn.execute(
                "SELECT folder_id, COUNT(*) AS n FROM kb_canvases"
                " WHERE folder_id IS NOT NULL GROUP BY folder_id"
            ).fetchall()
        }
    finally:
        conn.close()
    for f in folders:
        f["doc_count"] = doc_counts.get(f["id"], 0)
        f["canvas_count"] = canvas_counts.get(f["id"], 0)
    return folders


def _doc_exists(doc_id: str) -> bool:
    conn = db._get_conn()
    try:
        return conn.execute(
            "SELECT 1 FROM kb_documents WHERE id = ?", (doc_id,)
        ).fetchone() is not None
    finally:
        conn.close()


# ── 文件夹 ──


@router.get("/knowledge/folders")
async def list_knowledge_folders(role_id: Optional[str] = None):
    folders = await asyncio.to_thread(_folder_rows, role_id)
    mapping = await asyncio.to_thread(org.doc_folder_map)
    return {"folders": folders, "doc_folders": mapping}


@router.post("/knowledge/folders")
async def create_knowledge_folder(req: FolderCreateRequest):
    try:
        return await asyncio.to_thread(org.create_folder, req.name)
    except org.KnowledgeOrgError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch("/knowledge/folders/{folder_id}")
async def patch_knowledge_folder(folder_id: str, req: FolderPatchRequest):
    try:
        folder = await asyncio.to_thread(
            org.update_folder, folder_id, name=req.name, open=req.open)
    except org.KnowledgeOrgError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if folder is None:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    return folder


@router.delete("/knowledge/folders/{folder_id}")
async def delete_knowledge_folder(folder_id: str):
    ok = await asyncio.to_thread(org.delete_folder, folder_id)
    if not ok:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    return {"deleted": True, "id": folder_id}


@router.put("/knowledge/docs/{doc_id}/folder")
async def put_knowledge_doc_folder(doc_id: str, req: DocFolderRequest):
    if not await asyncio.to_thread(_doc_exists, doc_id):
        raise HTTPException(status_code=404, detail="文档不存在")
    try:
        await asyncio.to_thread(org.set_doc_folder, doc_id, req.folder_id)
    except org.KnowledgeOrgError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"doc_id": doc_id, "folder_id": req.folder_id}


# ── 画布 ──


@router.get("/knowledge/canvases")
async def list_knowledge_canvases():
    return {"items": await asyncio.to_thread(org.list_canvases)}


@router.post("/knowledge/canvases")
async def create_knowledge_canvas(req: CanvasCreateRequest):
    try:
        return await asyncio.to_thread(
            org.create_canvas, req.title, folder_id=req.folder_id, nodes=req.nodes)
    except org.KnowledgeOrgError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/knowledge/canvases/{canvas_id}")
async def get_knowledge_canvas(canvas_id: str):
    canvas = await asyncio.to_thread(org.get_canvas, canvas_id)
    if canvas is None:
        raise HTTPException(status_code=404, detail="画布不存在")
    return canvas


@router.patch("/knowledge/canvases/{canvas_id}")
async def patch_knowledge_canvas(canvas_id: str, req: CanvasPatchRequest):
    kwargs: dict[str, Any] = {}
    if req.title is not None:
        kwargs["title"] = req.title
    if req.nodes is not None:
        kwargs["nodes"] = req.nodes
    if req.move_to_top:
        kwargs["folder_id"] = None
    elif req.folder_id is not None:
        kwargs["folder_id"] = req.folder_id
    try:
        canvas = await asyncio.to_thread(org.update_canvas, canvas_id, **kwargs)
    except org.KnowledgeOrgError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if canvas is None:
        raise HTTPException(status_code=404, detail="画布不存在")
    return canvas


@router.delete("/knowledge/canvases/{canvas_id}")
async def delete_knowledge_canvas(canvas_id: str):
    ok = await asyncio.to_thread(org.delete_canvas, canvas_id)
    if not ok:
        raise HTTPException(status_code=404, detail="画布不存在")
    return {"deleted": True, "id": canvas_id}
