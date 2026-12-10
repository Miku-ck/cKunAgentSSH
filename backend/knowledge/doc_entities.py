"""按文档查「本文提到的实体」——笺纸内联实体 chip 的数据源。

刻意不进 graph_store.py：那个文件已贴着 800 行门禁（797 行），再加就红。
这里只做一次确定性 SQL：**零 schema 变更、零 LLM、零写入**。

口径：
- 只取该 doc 的 mention 行，按 entity_id 聚合 surface；同一实体在不同切片里
  可能有多种写法（`Kubernetes` / `k8s`），全部回给前端做正文匹配。
- 墓碑实体（merged / rejected）不回：它们不该在正文里重新冒出来。
- `offset` 是 surface 在切片内的下标，跨块映射要靠 chunk 边界，前端笺纸是
  markdown 块编辑器、没有 chunk 概念，所以这里只回 surface，由前端按文本匹配。
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Any

from db import _conn as _conn_mod

from . import graph_store


def doc_entities(doc_id: str, limit: int, acl_sql: str,
                 acl_params: tuple) -> "list[dict[str, Any]]":
    """返回该文档里出现过的实体及其所有 surface（按 mention 数降序、名字升序）。

    `acl_sql` / `acl_params` 是 `acl.visible_docs_clause` 的产物：文档对该角色不可见时
    这里必须回空，而不是把实体名与 surface 写法漏出去（实体名本身就是文档内容的摘要）。
    """
    conn = _conn_mod._get_conn()
    try:
        rows = conn.execute(
            "SELECT m.entity_id AS id, e.name AS name, e.type AS type, "
            "e.status AS status, m.surface AS surface, m.offset AS offset "
            "FROM kb_mentions m JOIN kb_entities e ON e.id = m.entity_id "
            "JOIN kb_documents d ON d.id = m.doc_id "
            "WHERE m.doc_id = ? AND e.status NOT IN ('merged', 'rejected') "
            f"AND {acl_sql} "
            "ORDER BY m.id",
            (doc_id, *acl_params),
        ).fetchall()
    finally:
        conn.close()

    # OrderedDict 保留首次出现顺序；表面写法去重且过滤空白
    grouped: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for r in rows:
        eid = r["id"]
        if eid not in grouped:
            grouped[eid] = {
                "id": eid,
                "name": r["name"],
                "type": r["type"],
                "status": r["status"],
                "surfaces": [],
                "mentions": 0,
            }
        item = grouped[eid]
        surface = str(r["surface"] or "").strip()
        if surface and surface not in item["surfaces"]:
            item["surfaces"].append(surface)
        item["mentions"] += 1

    out = sorted(grouped.values(), key=lambda x: (-x["mentions"], x["name"]))[:limit]
    for item in out:
        # surfaces 长的排前面：正文里 `Kubernetes` 与 `K8s` 同处时优先标长写法
        item["surfaces"].sort(key=len, reverse=True)
    return [{k: v for k, v in item.items() if k != "mentions"} for item in out]


def doc_entity_relations(doc_id: str, limit: int, acl_sql: str,
                         acl_params: tuple) -> "list[dict[str, Any]]":
    """本文实体之间的语义关系 —— 统一图里点文档节点后「查看实体之间的关系」的数据源。

    口径与 `doc_entities` 对齐：
    - 关系**两端都必须在本文出现过**（kb_mentions 有行），否则不回 —— 用户点开的是
      这篇笔记，冒出半边不在文内的关系会让人误读成「文中说过的因果」；
    - 任一端是墓碑实体（merged / rejected）不回；关系本身被驳回（rejected）不回；
    - 文档对该角色不可见时回空（同 `doc_entities`：关系两端就是文档内容的摘要）；
    - 权重降序，超 limit 截断（limit 由路由层校验，越界 422）。
    """
    conn = _conn_mod._get_conn()
    try:
        rows = conn.execute(
            "SELECT r.id AS id, r.src_id AS src_id, r.dst_id AS dst_id, "
            "r.rel_type AS rel_type, r.weight AS weight, r.confidence AS confidence, "
            "r.evidence_count AS evidence_count, r.status AS status "
            "FROM kb_relations r "
            "WHERE r.status IN (?,?) "
            "AND r.src_id IN (SELECT entity_id FROM kb_mentions WHERE doc_id = ?) "
            "AND r.dst_id IN (SELECT entity_id FROM kb_mentions WHERE doc_id = ?) "
            "AND EXISTS (SELECT 1 FROM kb_entities se WHERE se.id = r.src_id "
            "  AND se.status NOT IN ('merged','rejected')) "
            "AND EXISTS (SELECT 1 FROM kb_entities de WHERE de.id = r.dst_id "
            "  AND de.status NOT IN ('merged','rejected')) "
            f"AND EXISTS (SELECT 1 FROM kb_documents d WHERE d.id = ? AND {acl_sql}) "
            "ORDER BY r.weight DESC, r.id LIMIT ?",
            (graph_store.STATUS_ACTIVE, graph_store.STATUS_PENDING,
             doc_id, doc_id, doc_id, *acl_params, max(1, int(limit))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
