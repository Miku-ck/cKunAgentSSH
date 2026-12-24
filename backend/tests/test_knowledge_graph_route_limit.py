"""知识图谱端点与前端渲染层的跨端契约。

守两件曾真实漏掉的事：
1. `/knowledge/graph` 的 `limit` 上限必须宽于前端渲染上限
   （`useKnowledgeGraph.KG_MAX_NODES`）。曾因图谱端点沿用列表端的 `le=500`
   而前端传 600，参数校验在路由层直接 422 —— 库里有没有数据都一样，图谱页恒加载失败。
2. 图谱端点不是分页列表：默认 200、hops 0..3 的口径要钉住，别被后续「统一分页」改回去。

测试只用路由层的参数校验（不建库）：越界时 FastAPI 在进入 handler 之前就返回 422，
所以这里断言的是「契约本身」，与 fixture 无关。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.knowledge_graph import router as knowledge_graph_router

# 前端 frontend/composables/useKnowledgeGraph.ts 的两个上限。改任一侧都要同步另一侧，
# 这两个常量就是两侧的锚点。
FRONTEND_MAX_NODES = 600
FRONTEND_MAX_DOCS = 400


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(knowledge_graph_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _status(client, **params) -> int:
    return client.get("/api/knowledge/graph", params=params).status_code


def _doc_status(client, **params) -> int:
    return client.get("/api/knowledge/graph/docs", params=params).status_code


# ── 1. limit 上限必须容纳前端渲染上限 ────────────────────────────────────────


def test_graph_accepts_frontend_render_cap(client):
    """前端按 KG_MAX_NODES 传 limit：这一档必须过校验（不是 422）。"""
    assert _status(client, limit=FRONTEND_MAX_NODES) != 422


def test_graph_still_rejects_limit_beyond_route_cap(client):
    """上限不是「放开不校验」：超过路由 cap 仍然 422，防止一次拉爆整库。"""
    assert _status(client, limit=1001) == 422


def test_graph_rejects_non_positive_limit(client):
    assert _status(client, limit=0) == 422


def test_graph_limit_cap_is_not_the_list_pagination_cap(client):
    """图谱端点的 cap 必须严格大于列表端的 500，否则前端渲染上限无处安放。"""
    import inspect

    from routes import knowledge_graph

    src = inspect.getsource(knowledge_graph.get_knowledge_graph)
    assert "le=1000" in src, "图谱端点上限被改回了列表分页档，会重新触发 422"


def test_doc_graph_accepts_frontend_render_cap(client):
    """文档视角不能复用实体图上限：它的路由 cap 是 400，前端必须按 400 传。"""
    assert _doc_status(client, limit=FRONTEND_MAX_DOCS) != 422
    assert _doc_status(client, limit=FRONTEND_MAX_NODES) == 422


def test_doc_graph_route_cap_matches_internal_doc_cap(client):
    """路由 cap 与 doc_graph.MAX_DOCS 同档：放大到 1000 也只回 400 篇，没意义。"""
    import inspect

    from knowledge import doc_graph as doc_graph_mod
    from routes import knowledge_graph

    src = inspect.getsource(knowledge_graph.get_knowledge_doc_graph)
    assert "le=400" in src
    assert doc_graph_mod.MAX_DOCS == FRONTEND_MAX_DOCS


# ── 2. hops 口径 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("hops", [0, 1, 2, 3])
def test_graph_accepts_supported_hops(client, hops):
    assert _status(client, hops=hops) != 422


@pytest.mark.parametrize("hops", [-1, 4])
def test_graph_rejects_out_of_range_hops(client, hops):
    assert _status(client, hops=hops) == 422


# ── 3. 列表端仍按分页档收口（别被图谱端点带偏）──────────────────────────────


def test_entity_list_keeps_pagination_cap(client):
    """实体列表是分页端点：500 仍可用、501 仍 422，与图谱端点互不影响。"""
    assert client.get("/api/knowledge/entities", params={"limit": 500}).status_code != 422
    assert client.get("/api/knowledge/entities", params={"limit": 501}).status_code == 422
