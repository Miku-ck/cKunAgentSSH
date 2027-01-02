"""新版智能体轨迹 API（Trace / Span / Event 三层模型）— 与旧轨迹接口并存且互不干扰。

旧接口 ``GET /agent/runs`` 与 ``GET /agent/runs/{id}/trace`` 保留在 routes/agent_trace.py，
响应契约逐字段不变；本模块提供新方案的一等公民接口（挂在 /api/traces 前缀下）：
  GET   /traces                          列表（状态/搜索/分页，含实时内存中运行）
  GET   /traces/diff                     两轨迹对齐比较（先静态路由后 /{trace_id}）
  GET   /traces/stats                    采集器队列/丢弃/落盘健康指标
  GET   /traces/{trace_id}               轨迹包（trace + spans 懒加载 + 消息流投影 + loop_alert + events）
  GET   /traces/{trace_id}/spans/{span_id} 单 Span 全文详情（按需解析该 Span 外置 blob）
  GET   /traces/{trace_id}/stream        SSE 实时增量帧（span.started / span.finished / trace.finished）
  PATCH /traces/{trace_id}               Trace 级评分 / 好评差评
  POST  /traces/{trace_id}/fork          离线分叉推演（Mock 工具返回 / 修改输入）
  PATCH /traces/{trace_id}/spans/{span_id}  Span 人工标注（thumb / annotation）
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/traces", tags=["agent-traces-v2"])


class TraceFeedbackPatch(BaseModel):
    score: Optional[float] = Field(default=None, ge=0.0, le=5.0)
    feedback: Optional[Literal["good", "bad", ""]] = None


class SpanAnnotationPatch(BaseModel):
    thumb: Optional[Literal["up", "down"]] = None
    annotation: Optional[str] = Field(default=None, max_length=2000)


class ForkRequest(BaseModel):
    anchor_span_id: str = Field(min_length=1, max_length=128)
    mode: Literal["mock", "prompt"] = "mock"
    value: Any = None


class ReflectRequest(BaseModel):
    feedback: str = Field(default="", max_length=32)


def _fields_set(model: BaseModel) -> set[str]:
    fs = getattr(model, "model_fields_set", None)
    if fs is None:
        fs = getattr(model, "__fields_set__", set())
    return set(fs or set())


@router.get("")
async def list_traces(
    status: Optional[str] = Query(default=None, max_length=32),
    q: Optional[str] = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    from agent_trace import service
    return await asyncio.to_thread(service.list_traces_page, status, q, limit, offset)


@router.get("/stats")
async def collector_stats():
    from agent_trace.collector import get_collector
    return get_collector().stats()


@router.get("/diff")
async def diff_traces(a: str = Query(min_length=1, max_length=128),
                      b: str = Query(min_length=1, max_length=128)):
    from agent_trace import service
    out = await asyncio.to_thread(service.diff_between, a, b)
    if out is None:
        raise HTTPException(status_code=404, detail="对比轨迹不存在")
    return out


@router.get("/{trace_id}")
async def get_trace(trace_id: str):
    from agent_trace import service
    bundle = await asyncio.to_thread(service.get_trace_bundle, trace_id)
    if bundle is None:
        raise HTTPException(status_code=404, detail="轨迹不存在")
    return bundle


@router.get("/{trace_id}/reflection")
async def get_reflection(trace_id: str):
    """读取该轨迹最新的结构化反思（L1 规则 + L2 LLM）。"""
    from agent.trace_reflection import get_trace_reflection

    out = await asyncio.to_thread(get_trace_reflection, trace_id)
    if out is None:
        raise HTTPException(status_code=404, detail="该轨迹尚未生成反思")
    return out


@router.post("/{trace_id}/reflect")
async def reflect_trace_endpoint(trace_id: str, body: Optional[ReflectRequest] = None):
    """手动触发轨迹反思（强制 L2，失败 fail-open 仍返回 L1）。"""
    from agent.trace_reflection import reflect_trace

    fb = body.feedback if body else ""
    out = await reflect_trace(trace_id, manual=True, feedback=fb)
    if out is None:
        raise HTTPException(status_code=404, detail="轨迹不存在")
    return out


@router.get("/{trace_id}/spans/{span_id}")
async def get_span_detail(trace_id: str, span_id: str):
    from agent_trace import service
    row = await asyncio.to_thread(service.get_span_detail, trace_id, span_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Span 不存在")
    return row


@router.get("/{trace_id}/stream")
async def stream_trace(trace_id: str):
    """实时 Span 增量 SSE：后端 Span 状态为唯一事实源，断线后客户端重拉 GET 对齐。"""
    from agent_trace.collector import get_collector

    collector = get_collector()

    async def gen():
        loop = asyncio.get_running_loop()
        q = collector.subscribe(trace_id, loop)
        try:
            yield f"event: trace.connected\ndata: {json.dumps({'trace_id': trace_id})}\n\n"
            while True:
                try:
                    frame = await asyncio.wait_for(q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                ev_name = str(frame.get("type") or "message")
                data = json.dumps(frame, ensure_ascii=False, default=str)
                yield f"event: {ev_name}\ndata: {data}\n\n"
                if frame.get("type") == "trace.finished":
                    break
        finally:
            collector.unsubscribe(trace_id, q)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.patch("/{trace_id}")
async def patch_trace(trace_id: str, body: TraceFeedbackPatch):
    from agent_trace import store

    fields = _fields_set(body)
    kw: dict[str, Any] = {}
    if "score" in fields:
        kw["score"] = body.score
    if "feedback" in fields:
        kw["feedback"] = body.feedback
    ok = await asyncio.to_thread(store.update_trace_feedback, trace_id, **kw)
    if not ok:
        raise HTTPException(status_code=404, detail="轨迹不存在或未接入新存储（旧格式轨迹只读）")
    if "feedback" in fields and body.feedback == "bad":
        # 人工差评触发 L2 轨迹反思（后台执行，fail-open）
        from agent.trace_reflection import schedule_reflection_for_run

        schedule_reflection_for_run(trace_id, manual=False, feedback="bad")
    row = await asyncio.to_thread(store.get_trace, trace_id)
    return row


@router.patch("/{trace_id}/spans/{span_id}")
async def patch_span(trace_id: str, span_id: str, body: SpanAnnotationPatch):
    from agent_trace import store

    fields = _fields_set(body)
    kw: dict[str, Any] = {}
    if "thumb" in fields:
        kw["thumb"] = body.thumb
    if "annotation" in fields:
        kw["annotation"] = body.annotation
    ok = await asyncio.to_thread(store.update_span_annotation, trace_id, span_id, **kw)
    if not ok:
        raise HTTPException(status_code=404, detail="Span 不存在或未接入新存储")
    row = await asyncio.to_thread(store.get_span, trace_id, span_id)
    return row


@router.post("/{trace_id}/fork")
async def fork_trace(trace_id: str, body: ForkRequest):
    from agent_trace import service
    try:
        out = await asyncio.to_thread(
            service.execute_fork, trace_id, body.anchor_span_id, body.mode, body.value,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if out is None:
        raise HTTPException(status_code=404, detail="源轨迹不存在")
    return out
