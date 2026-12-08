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


def doc_entities(doc_id: str, limit: int = 200) -> "list[dict[str, Any]]":
    """返回该文档里出现过的实体及其所有 surface（按 mention 数降序、名字升序）。"""
    conn = _conn_mod._get_conn()
    try:
        rows = conn.execute(
            "SELECT m.entity_id AS id, e.name AS name, e.type AS type, "
            "e.status AS status, m.surface AS surface, m.offset AS offset "
            "FROM kb_mentions m JOIN kb_entities e ON e.id = m.entity_id "
            "WHERE m.doc_id = ? AND e.status NOT IN ('merged', 'rejected') "
            "ORDER BY m.id",
            (doc_id,),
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
