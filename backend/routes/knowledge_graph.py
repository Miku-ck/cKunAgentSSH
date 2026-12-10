"""知识图谱路由（实体 / 关系 / 图谱查询 / 合并 / 校正 / 证据 / 审计）。

端点（全部挂在 `/api` 前缀下，由 main.py 的 `include_router(router, prefix="/api")` 决定）：

  GET    /knowledge/graph                      角色可见范围内的图谱子图
  GET    /knowledge/graph/docs                 文档视角子图（节点 = 文档，边 = 共现实体数）
  GET    /knowledge/docs/{doc_id}/entities     本文提到的实体（笺纸内联 chip）
  GET    /knowledge/docs/{doc_id}/relations    本文实体之间的语义关系（点文档节点 → 查看实体关系）
  GET    /knowledge/entities/{entity_id}/docs  提及该实体的文档（实体视角「点实体→文档节点」导航）
  GET    /knowledge/entities                   实体列表
  GET    /knowledge/entities/{entity_id}       实体详情（提及 / 关系 / 视角 / 审计）
  PATCH  /knowledge/entities/{entity_id}       改 name / type / aliases
  POST   /knowledge/entities/{entity_id}/merge 人工合并到 target_id
  POST   /knowledge/entities/{entity_id}/reject
  GET    /knowledge/relations                  关系列表
  POST   /knowledge/relations/{relation_id}/reject
  GET    /knowledge/relations/{relation_id}/evidence
  GET    /knowledge/audit                      变更历史

响应风格与 `routes/agent_memory.py` 一致：embedding BLOB 不出后端（只回 `has_embedding`），
分页 `limit` 走 `Query(..., ge=1, le=500)`；驳回一律 `status='rejected'`，不物理删。
"""
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from knowledge import acl, doc_entities, doc_graph, graph_store

router = APIRouter()


class EntityPatchRequest(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    aliases: Optional[list[str]] = None


class EntityMergeRequest(BaseModel):
    target_id: str = Field(..., min_length=1)


def _acl(role_id: Optional[str]) -> "tuple[str, tuple]":
    """角色可见性片段。给了 role 就 fail-closed 读它的 knowledge_scope；不给只放行 global。"""
    scope = acl.load_role_scope(role_id) if role_id else acl.SCOPE_ALL
    return acl.visible_docs_clause(role_id, scope)


@router.get("/knowledge/graph")
def get_knowledge_graph(
    role_id: Optional[str] = None,
    hops: int = Query(1, ge=0, le=3),
    # 图谱端点不是分页列表：limit 是「这一屏最多画多少实体」的上限，上限必须宽于
    # 前端渲染上限（useKnowledgeGraph.KG_MAX_NODES = 600）。曾因这里沿用列表端的
    # le=500 而恒 422 —— 参数校验在路由层，与库里有无数据无关，图谱页一调就红。
    limit: int = Query(200, ge=1, le=1000),
):
    """图谱子图：只含该角色可见文档产生的实体与关系（merged / rejected 是墓碑，不进图）。"""
    acl_sql, acl_params = _acl(role_id)
    return graph_store.graph(hops=hops, limit=limit, acl_sql=acl_sql, acl_params=acl_params)


@router.get("/knowledge/graph/docs")
def get_knowledge_doc_graph(
    role_id: Optional[str] = None,
    limit: int = Query(200, ge=1, le=400),
    min_shared: int = Query(1, ge=1, le=50),
):
    """文档视角子图：节点 = 文档，边 = 共现实体数（**统计相似度，不是语义关系**）。

    与 `/knowledge/graph` 是两套数据、两种线型，不要混着画：这里的边一律虚线 + 「共现 n」。
    """
    return doc_graph.doc_graph(role_id=role_id, limit=limit, min_shared=min_shared)


@router.get("/knowledge/docs/{doc_id}/entities")
def get_doc_entities(doc_id: str, role_id: Optional[str] = None,
                     limit: int = Query(200, ge=1, le=500)):
    """本文提到的实体与 surface 写法；merged / rejected 不回。

    文档对该角色不可见时回空列表（实体名与 surface 写法本身就是文档内容的摘要）。
    """
    acl_sql, acl_params = _acl(role_id)
    rows = doc_entities.doc_entities(doc_id, limit=limit, acl_sql=acl_sql, acl_params=acl_params)
    return {"entities": rows, "count": len(rows)}


@router.get("/knowledge/docs/{doc_id}/relations")
def get_doc_relations(doc_id: str, role_id: Optional[str] = None,
                      limit: int = Query(200, ge=1, le=500)):
    """本文实体之间的语义关系（统一图里点文档节点 → 查看实体关系）。

    只回两端都在本文提及过的 active / pending 关系；墓碑实体与驳回关系不回；
    文档对该角色不可见时回空列表。
    """
    acl_sql, acl_params = _acl(role_id)
    rows = doc_entities.doc_entity_relations(
        doc_id, limit=limit, acl_sql=acl_sql, acl_params=acl_params,
    )
    return {"relations": rows, "count": len(rows)}


@router.get("/knowledge/entities/{entity_id}/docs")
def get_entity_docs(
    entity_id: str,
    role_id: Optional[str] = None,
    # 一次点实体最多补的文档数：前端 MAX_ENTITY_DOCS = 24，路由 cap 留一倍余量。
    limit: int = Query(24, ge=1, le=100),
):
    """提及该实体的可见文档（实体视角「点实体 → 文档节点长进图」的数据源）。

    可见性与 `/knowledge/graph` 同一口径（`acl.visible_docs_clause`）；墓碑或不存在
    的实体回空列表不回 404 —— 驳回态节点在图上仍可点，导航不该炸。
    """
    return doc_graph.entity_docs(entity_id, role_id=role_id, limit=limit)


@router.get("/knowledge/entities")
def list_knowledge_entities(
    role_id: Optional[str] = None,
    q: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    acl_sql, acl_params = _acl(role_id)
    rows = graph_store.list_entities(
        q=q, status=status, limit=limit, offset=offset,
        acl_sql=acl_sql, acl_params=acl_params,
    )
    return {"entities": rows, "count": len(rows)}


@router.get("/knowledge/entities/{entity_id}")
def get_knowledge_entity(entity_id: str, role_id: Optional[str] = None,
                         limit: int = Query(50, ge=1, le=500)):
    """实体详情。实体不在该角色可见范围内时回 404（与「不存在」同一个形状，不泄露存在性）。"""
    acl_sql, acl_params = _acl(role_id)
    entity = graph_store.get_entity(entity_id)
    if not entity or not graph_store.entity_visible(entity_id, acl_sql, acl_params):
        raise HTTPException(status_code=404, detail="实体不存在")
    return {
        "entity": entity,
        "mentions": graph_store.entity_mentions(
            entity_id, limit=limit, acl_sql=acl_sql, acl_params=acl_params,
        ),
        "relations": graph_store.entity_relations(
            entity_id, acl_sql=acl_sql, acl_params=acl_params,
        ),
        "perspectives": graph_store.entity_perspectives(entity_id),
        "audit": graph_store.list_audit(
            entity_type="entity", entity_id=entity_id, limit=limit,
            acl_sql=acl_sql, acl_params=acl_params,
        ),
    }


@router.patch("/knowledge/entities/{entity_id}")
def patch_knowledge_entity(entity_id: str, req: EntityPatchRequest):
    """改 name / type / aliases；每一项改动写一行 kb_audit。"""
    if req.name is None and req.type is None and req.aliases is None:
        raise HTTPException(status_code=400, detail="没有要改的字段")
    if req.type is not None and req.type not in graph_store.ENTITY_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"非法 type: {req.type}（可选 {'/'.join(graph_store.ENTITY_TYPES)}）",
        )
    if req.name is not None and not req.name.strip():
        raise HTTPException(status_code=400, detail="name 不能为空")
    try:
        ok = graph_store.update_entity(
            entity_id, name=req.name, type=req.type, aliases=req.aliases, actor="user",
        )
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="实体不存在")
    return {"updated": True, "entity": graph_store.get_entity(entity_id)}


@router.post("/knowledge/entities/{entity_id}/merge")
def merge_knowledge_entity(entity_id: str, req: EntityMergeRequest):
    """人工合并：旧实体 status='merged'，mentions / relations / 视角改挂到 target_id。"""
    try:
        result = graph_store.merge_entities(entity_id, req.target_id, actor="user")
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"merged": True, **result}


@router.post("/knowledge/entities/{entity_id}/reject")
def reject_knowledge_entity(entity_id: str):
    """驳回 = status='rejected'（不物理删，证据与审计链保留）。"""
    if not graph_store.reject_entity(entity_id, actor="user"):
        raise HTTPException(status_code=404, detail="实体不存在")
    return {"rejected": True, "id": entity_id}


@router.get("/knowledge/relations")
def list_knowledge_relations(
    role_id: Optional[str] = None,
    q: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    acl_sql, acl_params = _acl(role_id)
    rows = graph_store.list_relations(
        q=q, status=status, limit=limit, offset=offset,
        acl_sql=acl_sql, acl_params=acl_params,
    )
    return {"relations": rows, "count": len(rows)}


@router.post("/knowledge/relations/{relation_id}/reject")
def reject_knowledge_relation(relation_id: str):
    if not graph_store.reject_relation(relation_id, actor="user"):
        raise HTTPException(status_code=404, detail="关系不存在")
    return {"rejected": True, "id": relation_id}


@router.get("/knowledge/relations/{relation_id}/evidence")
def get_relation_evidence(relation_id: str, role_id: Optional[str] = None,
                          limit: int = Query(50, ge=1, le=500)):
    """关系证据。关系不在该角色可见范围内时回 404（与「不存在」同一个形状）。"""
    acl_sql, acl_params = _acl(role_id)
    if not graph_store.get_relation(relation_id) or not graph_store.relation_visible(
        relation_id, acl_sql, acl_params,
    ):
        raise HTTPException(status_code=404, detail="关系不存在")
    rows = graph_store.relation_evidence(
        relation_id, limit=limit, acl_sql=acl_sql, acl_params=acl_params,
    )
    return {"evidence": rows, "count": len(rows)}


@router.get("/knowledge/audit")
def list_knowledge_audit(
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    role_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
):
    """变更历史。entity / relation / document 类型的行要对象在该角色可见范围内才回。"""
    acl_sql, acl_params = _acl(role_id)
    rows = graph_store.list_audit(
        entity_type=entity_type, entity_id=entity_id, limit=limit,
        acl_sql=acl_sql, acl_params=acl_params,
    )
    return {"audit": rows, "count": len(rows)}
