"""实体 / 关系的证据与审计读路径（带可见性裁剪）。

从 `graph_store.py` 拆出：那个文件已贴 800 行门禁，而这几条读路径必须接 `acl_sql`
才能**在 SQL 里**裁剪可见文档（绝不在 Python 里后过滤 —— 后过滤会把「有几条不可见证据」
的形状漏出去）。`graph_store` 尾部 re-export，`graph_store.entity_mentions(...)` 等旧
调用点与测试照常可用。

口径：
- 可见性判据与 `graph_store._visible_entity_clause` / `_visible_relation_clause` 同源：
  实体看「有没有落在可见文档里的 mention」，关系看「有没有落在可见文档里的证据」；
- `entity_mentions` 的 ACL 走 **chunk → 文档**（`kb_mentions.doc_id` 是冗余列，老数据可能
  是空串或指向已删文档），标题另起一个 LEFT JOIN 取 —— 标题缺失回 None，而不是把证据行
  整条吃掉；
- `list_audit` 按 `entity_type` 分别判可见性：`entity` / `relation` / `document` 要可见才回，
  其余类型（`kb_role` 等与文档无关的审计）照常回。
"""
from __future__ import annotations

from typing import Any

from db import _conn as _conn_mod

# 审计里与文档绑定的对象类型；其余类型（角色等）不涉及文档可见性。
_AUDIT_DOC_TYPES = ("entity", "relation", "document")


def entity_visible(entity_id: str, acl_sql: str = "", acl_params: tuple = ()) -> bool:
    """实体是否落在该角色的可见范围内（路由层据此把「不可见」翻成 404）。"""
    if not acl_sql:
        return True
    conn = _conn_mod._get_conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM kb_entities e WHERE e.id = ? "
            "AND EXISTS (SELECT 1 FROM kb_mentions m JOIN kb_documents d ON d.id = m.doc_id "
            f"WHERE m.entity_id = e.id AND {acl_sql})",
            (entity_id, *acl_params),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def relation_visible(relation_id: str, acl_sql: str = "", acl_params: tuple = ()) -> bool:
    """关系是否落在该角色的可见范围内（至少一条证据在可见文档里）。"""
    if not acl_sql:
        return True
    conn = _conn_mod._get_conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM kb_relations r WHERE r.id = ? "
            "AND EXISTS (SELECT 1 FROM kb_relation_evidence ev "
            "JOIN kb_chunks c ON c.id = ev.chunk_id JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE ev.relation_id = r.id AND {acl_sql})",
            (relation_id, *acl_params),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def entity_mentions(entity_id: str, limit: int = 50, acl_sql: str = "",
                    acl_params: tuple = ()) -> "list[dict[str, Any]]":
    """实体的出处切片（溯源用）：offset 是 surface 在切片正文里的起始下标。
    顺带 LEFT JOIN 文档标题（老数据 doc_id 可为空串，标题缺失回 None 由前端回落）——证据要给人看「哪篇笔记」，甩 `kd-xxxx` 等于没给。
    """
    acl = (f" AND EXISTS (SELECT 1 FROM kb_documents d WHERE d.id = c.doc_id AND {acl_sql})"
           if acl_sql else "")
    conn = _conn_mod._get_conn()
    try:
        rows = conn.execute(
            "SELECT m.chunk_id AS chunk_id, m.surface AS surface, m.offset AS offset, "
            "m.doc_id AS doc_id, dm.title AS doc_title, c.heading AS heading, "
            "c.char_start AS char_start, c.char_end AS char_end, "
            "(c.embedding IS NOT NULL) AS has_embedding FROM kb_mentions m "
            "JOIN kb_chunks c ON c.id = m.chunk_id LEFT JOIN kb_documents dm ON dm.id = m.doc_id "
            f"WHERE m.entity_id = ?{acl} ORDER BY m.id LIMIT ?",
            (entity_id, *acl_params, limit),
        ).fetchall()
        return [{**dict(r), "has_embedding": bool(r["has_embedding"])} for r in rows]
    finally:
        conn.close()


def entity_relations(entity_id: str, limit: int = 200, acl_sql: str = "",
                     acl_params: tuple = ()) -> "list[dict[str, Any]]":
    from .graph_store import _relation_public  # 局部导入：graph_store 尾部 re-export 本模块

    acl = (" AND EXISTS (SELECT 1 FROM kb_relation_evidence ev "
           "JOIN kb_chunks c ON c.id = ev.chunk_id JOIN kb_documents d ON d.id = c.doc_id "
           f"WHERE ev.relation_id = r.id AND {acl_sql})" if acl_sql else "")
    conn = _conn_mod._get_conn()
    try:
        rows = conn.execute(
            "SELECT r.* FROM kb_relations r WHERE (r.src_id = ? OR r.dst_id = ?)"
            f"{acl} ORDER BY r.weight DESC, r.id LIMIT ?",
            (entity_id, entity_id, *acl_params, limit),
        ).fetchall()
        return [_relation_public(r) for r in rows]
    finally:
        conn.close()


def list_audit(entity_type: "str | None" = None, entity_id: "str | None" = None,
               limit: int = 50, acl_sql: str = "", acl_params: tuple = ()) -> "list[dict[str, Any]]":
    conds = ["1=1"]
    params: list[Any] = []
    if entity_type:
        conds.append("a.entity_type = ?")
        params.append(entity_type)
    if entity_id:
        conds.append("a.entity_id = ?")
        params.append(entity_id)
    if acl_sql:
        # acl_sql 在三个 EXISTS 里各出现一次，参数也按出现顺序重复三遍。
        conds.append(
            "((a.entity_type = 'entity' AND EXISTS (SELECT 1 FROM kb_mentions m "
            f"JOIN kb_documents d ON d.id = m.doc_id WHERE m.entity_id = a.entity_id AND {acl_sql})) "
            "OR (a.entity_type = 'relation' AND EXISTS (SELECT 1 FROM kb_relation_evidence ev "
            "JOIN kb_chunks c ON c.id = ev.chunk_id JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE ev.relation_id = a.entity_id AND {acl_sql})) "
            "OR (a.entity_type = 'document' AND EXISTS (SELECT 1 FROM kb_documents d "
            f"WHERE d.id = a.entity_id AND {acl_sql})) "
            f"OR a.entity_type NOT IN ({','.join('?' * len(_AUDIT_DOC_TYPES))}))"
        )
        params.extend(acl_params * 3)
        params.extend(_AUDIT_DOC_TYPES)
    conn = _conn_mod._get_conn()
    try:
        rows = conn.execute(
            f"SELECT a.entity_type AS entity_type, a.entity_id AS entity_id, a.action AS action, "
            f"a.actor AS actor, a.old_value AS old_value, a.new_value AS new_value, "
            f"a.reason AS reason, a.created_at AS created_at FROM kb_audit a "
            f"WHERE {' AND '.join(conds)} ORDER BY a.id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def relation_evidence(relation_id: str, limit: int = 50, acl_sql: str = "",
                      acl_params: tuple = ()) -> "list[dict[str, Any]]":
    join = (f"JOIN kb_documents d ON d.id = c.doc_id AND {acl_sql} " if acl_sql else "")
    conn = _conn_mod._get_conn()
    try:
        rows = conn.execute(
            "SELECT ev.chunk_id AS chunk_id, ev.snippet AS snippet, ev.confidence AS confidence, "
            "c.doc_id AS doc_id, c.heading AS heading, c.char_start AS char_start, "
            "c.char_end AS char_end, (c.embedding IS NOT NULL) AS has_embedding "
            f"FROM kb_relation_evidence ev JOIN kb_chunks c ON c.id = ev.chunk_id {join}"
            "WHERE ev.relation_id = ? ORDER BY ev.id LIMIT ?",
            (*acl_params, relation_id, limit),
        ).fetchall()
        return [{**dict(r), "has_embedding": bool(r["has_embedding"])} for r in rows]
    finally:
        conn.close()
