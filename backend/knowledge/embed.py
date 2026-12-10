"""知识库批量向量化 —— 任何失败都留 NULL（仅 FTS 可检），绝不造伪向量。

客户端派生口径与 routes/agent.py 一致（默认模型配置的 base_url / api_key / 模型名），
另留一个可选覆盖键 `knowledge.embed_model_id`：换 embedding 模型等于旧向量整表作废，
这个逃生口必须是可选的，不能变成新的必填配置。

依赖方向：只碰 agent.memory.{embedding,vec} 与 db/*（见 knowledge/__init__.py）。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging

from agent.memory.embedding import EmbeddingClient, get_embedding_client
from agent.memory.vec import pack_vec

from . import store

logger = logging.getLogger(__name__)

EMBED_MODEL_KEY = "knowledge.embed_model_id"

# 单批条数：一次请求把整批 input 发给上游，批越大「一批失败 = 整批丢向量」的爆炸
# 半径越大；16 片约 12k token，离常见网关的 body 上限还远。
BATCH_SIZE = 16

# 与 EmbeddingClient 内部 `t[:8000]` 同口径；放在这里是为了让「超长切片怎么截」只有一份定义。
MAX_EMBED_CHARS = 8000


def resolve_embed_client() -> "EmbeddingClient | None":
    """按默认模型配置派生 embedding 客户端；`knowledge.embed_model_id` 可覆盖。

    拿不到可用配置（没配默认模型 / 缺 base_url 或模型名）时返回 None：调用方据此让
    切片停在「仅 FTS 可检」，不伪造向量。
    """
    from db.models_config import get_default_model, get_model_config
    from db.settings import get_app_setting

    override = (get_app_setting(EMBED_MODEL_KEY, "") or "").strip()
    cfg = None
    if override:
        cfg = get_model_config(override, mask_key=False)
        if cfg is None:
            logger.warning("%s=%r 指向的模型不存在，回落到默认模型", EMBED_MODEL_KEY, override)
    if cfg is None:
        cfg = get_default_model(mask_key=False)
    if not cfg:
        return None
    base_url = (cfg.get("base_url") or "").strip()
    model = (cfg.get("model_id") or cfg.get("name") or "").strip()
    if not base_url or not model:
        logger.warning("默认模型缺 base_url 或模型名，知识库切片仅 FTS 可检")
        return None
    return get_embedding_client(base_url, cfg.get("api_key") or "", model)


def embed_text(row: dict) -> str:
    """切片 → 送 embedding 的文本：标题路径与正文一起进向量（heading 是强特征）。"""
    return f"{row.get('heading') or ''} {row.get('content') or ''}".strip()[:MAX_EMBED_CHARS]


def _src(model: str, text: str) -> str:
    """向量来源指纹：换模型或改正文后旧向量可被识别出来（kb_chunks.embedding_src）。"""
    digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
    return f"{model or 'unknown'}|{digest}"


def pending_embed_chunk_ids(doc_id: str) -> "list[str]":
    """某文档里还没向量化的切片 id（embedding 失败留下的 NULL 由这里重试）。"""
    if not doc_id:
        return []
    rows = store.list_chunks(doc_id, limit=10000)
    return [r["id"] for r in rows if not r.get("has_embedding")]


async def embed_chunks(
    chunk_ids: "list[str]",
    *,
    client: "EmbeddingClient | None" = None,
    batch_size: int = BATCH_SIZE,
) -> int:
    """批量向量化给定切片并回写 embedding，返回成功条数。

    任一批失败（客户端返回 None / 上游报错）只跳过该批：切片留在 embedding=NULL，
    关键词路照常可检 —— 宁可少一路召回，也不入库一批假向量。
    """
    ids = [cid for cid in (chunk_ids or []) if cid]
    if not ids:
        return 0
    client = client or resolve_embed_client()
    if client is None:
        logger.debug("知识库 embedding 客户端不可用（未配置模型），切片仅 FTS 可检")
        return 0

    step = max(1, int(batch_size))
    model = getattr(client, "model", "")
    written = 0
    dim_checked = False
    for start in range(0, len(ids), step):
        rows = await asyncio.to_thread(store.get_chunks, ids[start:start + step])
        if not rows:
            continue
        texts = [embed_text(r) for r in rows]
        vecs = await client.embed(texts)
        if not vecs:
            logger.debug("知识库 embedding 批次失败（%d 片），留 NULL 走 FTS-only", len(rows))
            continue
        if not dim_checked:
            # 第一批回来才知道新模型的维度：此刻把库里其他维度的旧向量一次性作废并重排，
            # 否则它们既检索不到（长度不等）也不会被重算（has_embedding 仍为真）。
            dim_checked = True
            dim = len(vecs[0] or [])
            stale_docs = await asyncio.to_thread(store.clear_stale_embeddings, dim)
            if stale_docs:
                logger.warning(
                    "embedding 维度漂移（现 %d 维）：作废 %d 篇文档的旧向量并重排向量化",
                    dim, len(stale_docs))
                for doc_id in stale_docs:
                    await asyncio.to_thread(
                        store.enqueue_job, "embed", doc_id, {"doc_id": doc_id})
        for row, vec in zip(rows, vecs):
            if not vec:
                continue
            blob = pack_vec([float(v) for v in vec])
            ok = await asyncio.to_thread(
                store.set_chunk_embedding, row["id"], blob, _src(model, embed_text(row))
            )
            if ok:
                written += 1
    return written
