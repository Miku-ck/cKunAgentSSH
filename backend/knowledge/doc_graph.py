"""文档视角的图谱子图：节点 = 文档，边 = 两篇文档共现的实体数。

**这不是语义关系**。`kb_relations` 只连实体，文档与文档之间没有任何关系表；这里算的
是「两篇笔记共同提到了多少个实体」，纯属统计相似度。所以边一律带 `shared_entities`
计数，由渲染层画成虚线并标「共现 n」，与实体图里模型抽取的实线关系彻底区分开 ——
把两者混成同一种线，用户就再也分不清哪条是模型说的、哪条是算出来的。

零 schema 改动：只读 `kb_documents` / `kb_doc_folders` / `kb_folders` / `kb_mentions` /
`kb_entities`，不写一行。可见性沿用 `acl.visible_docs_clause`（只看文档级
visibility / status + 角色白名单）；**文件夹本身没有可见性字段**，因此只回「至少有一篇
可见文档落在其中」的文件夹名 —— 不这么做就会泄露「某个你看不到的文档所在的文件夹」。
"""
from __future__ import annotations

import logging
from typing import Any

from db import _conn as _conn_mod

from . import acl, graph_store

logger = logging.getLogger(__name__)

# 一屏最多画多少篇文档 / 多少条共现边。文档数天然远小于实体数，但共现对是平方级，
# 必须有闸 —— 超限按共现数降序截断并留 warning，不静默丢。
MAX_DOCS = 400
MAX_LINKS = 1200
# 边标签里最多带几个共现实体名，多了标签比线还长
MAX_SHARED_NAMES = 5
# 一次「点实体 → 文档节点长进图」最多补多少篇：hub 实体可能被几百篇文档提及，
# 全量追加既看不清也顶到渲染上限（前端 KG_MAX_NODES=600），必须有闸。
MAX_ENTITY_DOCS = 24


def _conn():
    return _conn_mod._get_conn()


def doc_graph(role_id: str | None = None, limit: int = MAX_DOCS,
              min_shared: int = 1) -> dict[str, Any]:
    """角色可见范围内的文档子图。

    返回 `{"documents": [...], "links": [...], "truncated": bool}`。
    `documents[].entity_count` 只数 active / pending 的实体（墓碑不算）。
    """
    scope = acl.load_role_scope(role_id) if role_id else acl.SCOPE_ALL
    acl_sql, acl_params = acl.visible_docs_clause(role_id, scope)
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT d.id AS id, d.title AS title, d.chunk_count AS chunk_count, "
            "d.updated_at AS updated_at, df.folder_id AS folder_id, f.name AS folder_name, "
            "(SELECT COUNT(DISTINCT m.entity_id) FROM kb_mentions m "
            " JOIN kb_entities e ON e.id = m.entity_id AND e.status IN (?,?) "
            " WHERE m.doc_id = d.id) AS entity_count "
            "FROM kb_documents d "
            "LEFT JOIN kb_doc_folders df ON df.doc_id = d.id "
            "LEFT JOIN kb_folders f ON f.id = df.folder_id "
            f"WHERE {acl_sql} "
            "ORDER BY d.updated_at DESC, d.id LIMIT ?",
            (graph_store.STATUS_ACTIVE, graph_store.STATUS_PENDING,
             *acl_params, max(1, min(int(limit), MAX_DOCS))),
        ).fetchall()
        docs = [
            {
                "id": r["id"],
                "title": r["title"] or "",
                "chunk_count": int(r["chunk_count"] or 0),
                "entity_count": int(r["entity_count"] or 0),
                "folder_id": r["folder_id"] or "",
                "folder_name": r["folder_name"] or "",
                "updated_at": r["updated_at"] or "",
            }
            for r in rows
        ]
        ids = {d["id"] for d in docs}
        links: list[dict[str, Any]] = []
        truncated = False
        if len(ids) >= 2:
            # 可见性下推到 SQL：两端各挂一次 ACL（da / db 两个别名）。不这么做就是全表
            # JOIN 出所有共现对再在 Python 里按可见集筛 —— 库里有几千篇文档时，绝大部分
            # 算力花在用户根本看不到的文档对上。
            src_sql, src_params = acl.visible_docs_clause(role_id, scope, table_alias="da")
            dst_sql, dst_params = acl.visible_docs_clause(role_id, scope, table_alias="db")
            pairs = conn.execute(
                "SELECT a.doc_id AS src, b.doc_id AS dst, "
                "COUNT(DISTINCT a.entity_id) AS shared "
                "FROM kb_mentions a JOIN kb_mentions b "
                "  ON a.entity_id = b.entity_id AND a.doc_id < b.doc_id "
                "JOIN kb_entities e ON e.id = a.entity_id AND e.status IN (?,?) "
                f"JOIN kb_documents da ON da.id = a.doc_id AND {src_sql} "
                f"JOIN kb_documents db ON db.id = b.doc_id AND {dst_sql} "
                "GROUP BY a.doc_id, b.doc_id HAVING shared >= ? "
                "ORDER BY shared DESC, src, dst LIMIT ?",
                (graph_store.STATUS_ACTIVE, graph_store.STATUS_PENDING,
                 *src_params, *dst_params,
                 max(1, int(min_shared)), MAX_LINKS + 1),
            ).fetchall()
            if len(pairs) > MAX_LINKS:
                truncated = True
                logger.warning(
                    "文档共现对超过上限 %d，只保留共现最多的 %d 条", MAX_LINKS, MAX_LINKS
                )
                pairs = pairs[:MAX_LINKS]
            for p in pairs:
                # 可见性在这里再兜一次：共现对是全表 JOIN 出来的，两端都可能不在可见集里
                if p["src"] not in ids or p["dst"] not in ids:
                    continue
                links.append({
                    "src": p["src"],
                    "dst": p["dst"],
                    "shared_entities": int(p["shared"] or 0),
                })
            names = _shared_names_bulk(conn, [(l["src"], l["dst"]) for l in links])
            for l in links:
                l["shared_names"] = names.get((l["src"], l["dst"]), [])
        return {"documents": docs, "links": links, "truncated": truncated}
    finally:
        conn.close()


def entity_docs(entity_id: str, role_id: str | None = None,
                limit: int = MAX_ENTITY_DOCS) -> dict[str, Any]:
    """提及某实体的可见文档 —— 实体视角「点实体 → 文档节点长进图」的数据源。

    与 `doc_graph` 同一行集口径：`kb_mentions` 关联 + `acl.visible_docs_clause`
    文档级可见性（只回 status='ready' 且该角色可见的文档）。文档行形状与
    `doc_graph().documents` 完全一致，前端复用同一份 `KgDocNode` 契约。

    实体不存在或已是墓碑（merged / rejected）时回空列表，**不报错** —— 图上驳回态
    节点仍可点，导航不该炸；merged 的提及已迁到目标实体，从旧实体查只会误导。
    """
    scope = acl.load_role_scope(role_id) if role_id else acl.SCOPE_ALL
    acl_sql, acl_params = acl.visible_docs_clause(role_id, scope)
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT status FROM kb_entities WHERE id = ?", (entity_id,)
        ).fetchone()
        if row is None or row["status"] not in (
            graph_store.STATUS_ACTIVE, graph_store.STATUS_PENDING,
        ):
            return {"documents": []}
        rows = conn.execute(
            "SELECT d.id AS id, d.title AS title, d.chunk_count AS chunk_count, "
            "d.updated_at AS updated_at, df.folder_id AS folder_id, f.name AS folder_name, "
            "(SELECT COUNT(DISTINCT m.entity_id) FROM kb_mentions m "
            " JOIN kb_entities e ON e.id = m.entity_id AND e.status IN (?,?) "
            " WHERE m.doc_id = d.id) AS entity_count "
            "FROM kb_mentions me "
            "JOIN kb_documents d ON d.id = me.doc_id "
            "LEFT JOIN kb_doc_folders df ON df.doc_id = d.id "
            "LEFT JOIN kb_folders f ON f.id = df.folder_id "
            f"WHERE me.entity_id = ? AND {acl_sql} "
            "ORDER BY d.updated_at DESC, d.id LIMIT ?",
            (graph_store.STATUS_ACTIVE, graph_store.STATUS_PENDING,
             entity_id, *acl_params, max(1, min(int(limit), MAX_ENTITY_DOCS))),
        ).fetchall()
        return {
            "documents": [
                {
                    "id": r["id"],
                    "title": r["title"] or "",
                    "chunk_count": int(r["chunk_count"] or 0),
                    "entity_count": int(r["entity_count"] or 0),
                    "folder_id": r["folder_id"] or "",
                    "folder_name": r["folder_name"] or "",
                    "updated_at": r["updated_at"] or "",
                }
                for r in rows
            ]
        }
    finally:
        conn.close()


def _shared_names_bulk(conn, pairs: "list[tuple[str, str]]") -> "dict[tuple[str, str], list[str]]":
    """所有共现对的共现实体名（每对按提及数降序取前 MAX_SHARED_NAMES 个），一次取完。

    逐对发查询时 1200 条边就是 1200 次往返；对列表塞进 CTE 后用 ROW_NUMBER 按对分区截断，
    边再多也只发一条 SQL。
    """
    if not pairs:
        return {}
    values = " UNION ALL ".join("SELECT ? AS src, ? AS dst" for _ in pairs)
    rows = conn.execute(
        f"WITH pairs(src, dst) AS ({values}) "
        "SELECT src, dst, name FROM ("
        " SELECT p.src AS src, p.dst AS dst, e.name AS name, "
        "  ROW_NUMBER() OVER (PARTITION BY p.src, p.dst "
        "   ORDER BY e.mention_count DESC, e.id) AS rn "
        " FROM pairs p "
        " JOIN kb_mentions m1 ON m1.doc_id = p.src "
        " JOIN kb_mentions m2 ON m2.doc_id = p.dst AND m2.entity_id = m1.entity_id "
        " JOIN kb_entities e ON e.id = m1.entity_id AND e.status IN (?,?)"
        f") WHERE rn <= ?",
        (*[v for pair in pairs for v in pair],
         graph_store.STATUS_ACTIVE, graph_store.STATUS_PENDING, MAX_SHARED_NAMES),
    ).fetchall()
    out: "dict[tuple[str, str], list[str]]" = {}
    for r in rows:
        out.setdefault((r["src"], r["dst"]), []).append(r["name"])
    return out
