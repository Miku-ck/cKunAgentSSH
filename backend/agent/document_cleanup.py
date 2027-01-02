"""文档产物生命周期清理 — 保留天数 / 数量 / 容量配额。

策略（均可经环境变量覆盖）：
- CKUN_DOCUMENTS_RETENTION_DAYS：默认 30 天，超过则清理；
- CKUN_DOCUMENTS_MAX_COUNT：默认 200 份，超出保留最新；
- CKUN_DOCUMENTS_MAX_BYTES：默认 200MB，超出按从旧到新清理；
- 清理同时删除受控目录文件与 documents 索引行（软删除），消息卡片下载时
  收到 404 并提示「文档不存在或已失效」。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Any, Optional

from agent.document_store import documents_dir
from db import document_index

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 30
DEFAULT_MAX_COUNT = 200
DEFAULT_MAX_TOTAL_BYTES = 200 * 1024 * 1024
CLEANUP_INITIAL_DELAY_S = 60.0
CLEANUP_INTERVAL_S = 6 * 3600.0

_DOC_FILE_RE = re.compile(r"^([0-9a-f]{12})__")


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("[documents] 环境变量 %s=%r 非法，回退默认 %s", name, raw, default)
        return default


def get_lifecycle_policy() -> dict[str, int]:
    """读取当前生命周期策略（env 覆盖默认值）。"""
    return {
        "retention_days": _env_int("CKUN_DOCUMENTS_RETENTION_DAYS", DEFAULT_RETENTION_DAYS, 0),
        "max_count": _env_int("CKUN_DOCUMENTS_MAX_COUNT", DEFAULT_MAX_COUNT, 1),
        "max_total_bytes": _env_int("CKUN_DOCUMENTS_MAX_BYTES", DEFAULT_MAX_TOTAL_BYTES, 0),
    }


def _scan_documents() -> list[dict[str, Any]]:
    """扫描受控目录中的文档文件，合并索引元数据（不跟随目录/符号链接）。"""
    directory = documents_dir()
    if not directory.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    try:
        paths = list(directory.iterdir())
    except OSError as e:
        logger.warning("[documents] 扫描受控目录失败: %s", e)
        return []
    for path in paths:
        if not path.is_file() or path.is_symlink():
            continue
        match = _DOC_FILE_RE.match(path.name)
        if not match:
            continue
        doc_id = match.group(1)
        try:
            stat = path.stat()
            row = document_index.get_document(doc_id)
        except Exception as e:  # noqa: BLE001 — 单个文件异常不影响其余清理
            logger.debug("[documents] 读取产物元数据失败 id=%s: %s", doc_id, e)
            continue
        created_at = int((row or {}).get("created_at") or stat.st_mtime)
        entries.append({
            "id": doc_id,
            "path": path,
            "size_bytes": int(stat.st_size),
            "created_at": created_at,
            "deleted_at": int((row or {}).get("deleted_at") or 0),
            "indexed": row is not None,
        })
    return entries


def cleanup_documents(
    *,
    now: Optional[int] = None,
    retention_days: Optional[int] = None,
    max_count: Optional[int] = None,
    max_total_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """按策略清理过期/超量/超容量的文档文件与索引行，返回清理摘要。"""
    policy = get_lifecycle_policy()
    days = policy["retention_days"] if retention_days is None else max(0, int(retention_days))
    limit_count = policy["max_count"] if max_count is None else max(1, int(max_count))
    limit_bytes = policy["max_total_bytes"] if max_total_bytes is None else max(0, int(max_total_bytes))
    ts = int(time.time() if now is None else now)

    entries = _scan_documents()
    # 最新在前；同秒时用文件大小/路径稳定排序（文件名含 id，确定性）
    entries.sort(key=lambda e: (e["created_at"], e["path"].name), reverse=True)

    delete_reasons: dict[str, str] = {}
    kept_count = 0
    kept_bytes = 0
    for entry in entries:
        doc_id = entry["id"]
        if entry["deleted_at"]:
            delete_reasons[doc_id] = "orphan_deleted"
            continue
        if days > 0 and ts - entry["created_at"] > days * 86400:
            delete_reasons[doc_id] = "expired"
            continue
        if kept_count >= limit_count:
            delete_reasons[doc_id] = "over_count"
            continue
        if limit_bytes > 0 and kept_count > 0 and kept_bytes + entry["size_bytes"] > limit_bytes:
            delete_reasons[doc_id] = "over_size"
            continue
        kept_count += 1
        kept_bytes += entry["size_bytes"]

    deleted_ids: list[str] = []
    freed_bytes = 0
    for entry in entries:
        doc_id = entry["id"]
        if doc_id not in delete_reasons:
            continue
        try:
            entry["path"].unlink(missing_ok=True)
        except OSError as e:
            logger.warning("[documents] 清理文件失败 id=%s: %s", doc_id, e)
            continue
        if entry["indexed"]:
            try:
                document_index.mark_deleted(doc_id)
            except Exception as e:  # noqa: BLE001 — 索引软删除失败仅记录，文件已移除
                logger.warning("[documents] 标记索引删除失败 id=%s: %s", doc_id, e)
        deleted_ids.append(doc_id)
        freed_bytes += entry["size_bytes"]

    if deleted_ids:
        logger.info(
            "[documents] 生命周期清理完成：删除 %s 份，释放 %s 字节（%s）",
            len(deleted_ids), freed_bytes, ",".join(sorted(set(delete_reasons.values()))),
        )
    return {
        "scanned": len(entries),
        "deleted_count": len(deleted_ids),
        "deleted_ids": deleted_ids,
        "freed_bytes": freed_bytes,
        "reasons": delete_reasons,
        "policy": {"retention_days": days, "max_count": limit_count, "max_total_bytes": limit_bytes},
    }


async def document_cleanup_loop(
    initial_delay_s: float = CLEANUP_INITIAL_DELAY_S,
    interval_s: float = CLEANUP_INTERVAL_S,
) -> None:
    """后台定期清理循环（启动后延迟首跑，避免阻塞就绪关键路径）。"""
    await asyncio.sleep(max(0.0, initial_delay_s))
    while True:
        try:
            await asyncio.to_thread(cleanup_documents)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — 后台清理失败不终止循环
            logger.warning("[documents] 生命周期清理任务异常: %s", e)
        await asyncio.sleep(max(1.0, interval_s))
