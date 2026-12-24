"""知识角色与用户画像路由（P5 人格层）。

端点形状照 `frontend/api/knowledge.ts` 的 `knowledgeApi` 契约：列表包一层 `{roles}` /
`{items}`，单对象端点（创建 / 详情 / PATCH / 从人格复制）**直接返回实体本身**，
删除与白名单写入返回 `{ok: true}`。分页 limit 统一 `Query(50, ge=1, le=500)`。

本文件只定义 `router`，前缀 `/api` 由 main.py 的注册区统一加（与 agent_memory
等同一写法）。
"""
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from knowledge import roles as kbroles
from knowledge import style_learner

router = APIRouter()

Scope = Literal["all", "whitelist", "none"]


class RoleCreateRequest(BaseModel):
    name: str
    identity: str = ""
    tone: str = ""
    values_text: str = ""
    style: str = ""
    knowledge_scope: Scope = "all"


class RolePatchRequest(BaseModel):
    name: Optional[str] = None
    identity: Optional[str] = None
    tone: Optional[str] = None
    values_text: Optional[str] = None
    style: Optional[str] = None
    knowledge_scope: Optional[Scope] = None


class RoleDocsRequest(BaseModel):
    doc_ids: list[str] = Field(default_factory=list)


class ProfilePatchRequest(BaseModel):
    value: Optional[str] = None
    pinned: Optional[int] = Field(None, ge=0, le=1)


class PerspectiveRequest(BaseModel):
    role_id: str = Field(..., min_length=1)
    stance: str = Field("", max_length=2000)
    weight: float = Field(1.0, ge=0.0, le=10.0)


@router.get("/knowledge/roles")
def list_knowledge_roles(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """知识角色列表（前端角色条）。"""
    return {"roles": kbroles.list_roles(limit=limit, offset=offset)}


@router.post("/knowledge/roles")
def create_knowledge_role(req: RoleCreateRequest):
    """建角色；角色名为空或 scope 非法 → 400。"""
    try:
        rid = kbroles.create_role(
            name=req.name,
            identity=req.identity,
            tone=req.tone,
            values_text=req.values_text,
            style=req.style,
            knowledge_scope=req.knowledge_scope,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return kbroles.get_role(rid)


@router.get("/knowledge/roles/{role_id}")
def get_knowledge_role(role_id: str):
    row = kbroles.get_role(role_id)
    if not row:
        raise HTTPException(status_code=404, detail="角色不存在")
    return row


@router.patch("/knowledge/roles/{role_id}")
def patch_knowledge_role(role_id: str, req: RolePatchRequest):
    """局部更新；只提交了的字段才会写（exclude_unset），空 patch 原样返回。"""
    if not kbroles.get_role(role_id):
        raise HTTPException(status_code=404, detail="角色不存在")
    fields = req.model_dump(exclude_unset=True)
    if fields:
        try:
            kbroles.update_role(role_id, **fields)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    return kbroles.get_role(role_id)


@router.delete("/knowledge/roles/{role_id}")
def delete_knowledge_role(role_id: str):
    if not kbroles.delete_role(role_id):
        raise HTTPException(status_code=404, detail="角色不存在")
    return {"ok": True}


@router.post("/knowledge/roles/from-persona/{persona_id}")
def create_role_from_persona(persona_id: str):
    """一次性从 cKunBot 人格复制为知识角色（只记 source_persona_id，运行时不建依赖）。

    人格不存在（或 cKunBot 库未就绪）→ 404；复制出的角色之后与该人格再无关系。
    """
    rid = kbroles.copy_from_persona(persona_id)
    if not rid:
        raise HTTPException(status_code=404, detail="人格不存在")
    return kbroles.get_role(rid)


@router.get("/knowledge/roles/{role_id}/docs")
def get_role_docs(role_id: str):
    """该角色的白名单文档 id 列表。"""
    if not kbroles.get_role(role_id):
        raise HTTPException(status_code=404, detail="角色不存在")
    return {"doc_ids": kbroles.list_role_docs(role_id)}


@router.put("/knowledge/roles/{role_id}/docs")
def put_role_docs(role_id: str, req: RoleDocsRequest):
    """整体替换白名单；含不存在的文档 id → 400（旧授权关系整体回滚，不留半截）。"""
    if not kbroles.get_role(role_id):
        raise HTTPException(status_code=404, detail="角色不存在")
    try:
        kbroles.set_role_docs(role_id, req.doc_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@router.get("/knowledge/profile")
def list_knowledge_profile(
    kind: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """用户画像列表（pinned 优先，其次 score 降序）。前端 `knowledgeApi.getProfile` 一直在调
    这个端点 —— 只有 PATCH 而没有 GET 时，画像页永远是空的。
    """
    items = style_learner.list_profile(kind=kind, limit=limit, offset=offset)
    return {"items": items, "count": len(items)}


@router.patch("/knowledge/profile/{item_id}")
def patch_knowledge_profile(item_id: str, req: ProfilePatchRequest):
    """用户显式改 value / 置顶（pinned 是唯一允许覆盖画像项的入口）。"""
    item = style_learner.update_item(item_id, value=req.value, pinned=req.pinned)
    if not item:
        raise HTTPException(status_code=404, detail="画像项不存在")
    return item


# ── 实体视角（站在哪个角色的立场看这个实体）──────────────────────────────────
#
# `kb_entity_perspectives` 是「知识角色 ↔ 知识图谱」唯一的连接点：实体详情面板读它，
# 但曾长期只有读没有写 —— 前端那句「还没有角色表达过观点」永远成立。写入端点补在这里
# （而不是 knowledge_graph.py）：视角的主语是角色，可见范围与角色同域。


@router.get("/knowledge/entities/{entity_id}/perspectives")
def list_entity_perspectives(
    entity_id: str,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """某实体的全部角色视角（带 role_name；图谱着色与实体详情面板共用）。"""
    return {
        "perspectives": kbroles.list_perspectives(
            entity_id=entity_id, limit=limit, offset=offset
        )
    }


@router.put("/knowledge/entities/{entity_id}/perspectives")
def put_entity_perspective(entity_id: str, req: PerspectiveRequest):
    """写/改一个角色视角（UPSERT）。实体或角色不存在 → 404。"""
    try:
        kbroles.set_perspective(entity_id, req.role_id, req.stance, req.weight)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {
        "perspectives": kbroles.list_perspectives(entity_id=entity_id, limit=500)
    }


@router.delete("/knowledge/entities/{entity_id}/perspectives/{role_id}")
def delete_entity_perspective(entity_id: str, role_id: str):
    """删一个视角；本来就不存在 → 404（幂等由调用方判，这里不假装成功）。"""
    if not kbroles.delete_perspective(entity_id, role_id):
        raise HTTPException(status_code=404, detail="视角不存在")
    return {"ok": True}
