"""知识角色 CRUD / 可见性 / 实体视角（kb_roles 域）。

角色是知识层的**视角标注主体**，不是人格：库里一条事实、多条视角，标注只用于
可见性裁剪与检索排序，不改变事实本身。

kb_roles 刻意不 import bot 域：知识层一旦 import `bot.*`，就把 cKunBot 与运维
Agent 的「零打通」破了。「从人格复制」是一次性动作 —— 裸 SQL 只读 bot_personas
写 kb_roles 并记 source_persona_id，**运行时不建立任何依赖**（人格改了也不会
回灌到角色，角色也不会去查人格）。

可见性 = knowledge_scope + kb_role_docs 白名单 + kb_documents.visibility：片段
构造在 knowledge/acl.py，本模块只解析 scope 并把片段 AND 进自己的查询
（过滤必须在 SQL 层做，检索完再后过滤会让 top_k 缩水、RRF 名次失真）。

依赖方向：只 import `db/*` 与本包（acl / store），不碰 bot.* / routes.* / agent.tools.*。
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from db import _conn as _conn_mod
from db._util import _new_id, _now

from . import acl, store

logger = logging.getLogger(__name__)

_AUDIT_TYPE = "kb_role"
_SCOPES = (acl.SCOPE_ALL, acl.SCOPE_WHITELIST, acl.SCOPE_NONE)

# update_role 允许改的列：拼进 SQL 前必须逐个过这张表（列名全部是本模块字面量，
# 不接受外部入参；下面仍过一遍裸标识符守卫，手滑改出空格/引号时当场抛）。
_ROLE_UPDATABLE = frozenset({
    "name", "identity", "tone", "values_text", "style", "knowledge_scope", "enabled",
})

# 从人格复制时读的列：只取自由文本分区，枚举档位（reply_style / reaction_style
# 等）不搬 —— 搬过来要么得 import bot 的档位文案，要么把英文枚举值直接喂进
# 知识库 prompt，两条都比「留空让用户自己写」差。
_PERSONA_COLUMNS = (
    "name, personality, background, address_user, likes_landmines, dialogue_samples"
)


def _conn():
    return _conn_mod._get_conn()


def _check_scope(scope: object) -> str:
    """knowledge_scope 只认 all / whitelist / none。

    非法值当场抛而不是回落成 all：scope 是「读不读知识」的闸门，回落会把
    「配错了」悄悄放大成「读全部」（同 acl.py 的 fail-closed 口径）。
    """
    value = str(scope or "").strip()
    if value not in _SCOPES:
        raise ValueError(f"非法 knowledge_scope: {scope!r}（只允许 all / whitelist / none）")
    return value


def _dump(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


# ── 角色 CRUD ──


def create_role(
    *,
    name: str,
    identity: str = "",
    tone: str = "",
    values_text: str = "",
    style: str = "",
    knowledge_scope: str = acl.SCOPE_ALL,
    source_persona_id: "str | None" = None,
    reason: str = "",
) -> str:
    """建角色，返回 id。name 为空或 scope 非法时抛 ValueError（调用方转 400）。"""
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("角色名不能为空")
    scope = _check_scope(knowledge_scope)
    rid = f"kr-{_new_id()}"
    now = _now()
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles (id, name, identity, tone, values_text, style, "
            "knowledge_scope, source_persona_id, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                rid, clean_name, identity or "", tone or "", values_text or "",
                style or "", scope, source_persona_id, now, now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    store.write_audit(
        _AUDIT_TYPE, rid, "CREATE",
        new_value=_dump({
            "name": clean_name, "knowledge_scope": scope,
            "source_persona_id": source_persona_id,
        }),
        reason=reason,
    )
    return rid


def get_role(role_id: str) -> "dict[str, Any] | None":
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM kb_roles WHERE id = ?", (role_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_roles(limit: int = 50, offset: int = 0) -> "list[dict[str, Any]]":
    """全部角色（按建库顺序，前端角色条要稳定，不能按名字重排后跳来跳去）。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM kb_roles ORDER BY created_at, id LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_role(role_id: str, **fields: Any) -> bool:
    """按白名单列更新；未知列忽略，角色不存在返回 False。"""
    cols = [c for c in fields if c in _ROLE_UPDATABLE]
    if not cols:
        return False
    _conn_mod._assert_sql_ident_list(",".join(cols))
    values: list[Any] = []
    for col in cols:
        value = fields[col]
        if col == "knowledge_scope":
            value = _check_scope(value)
        elif col == "name":
            value = str(value or "").strip()
            if not value:
                raise ValueError("角色名不能为空")
        elif col == "enabled":
            value = 1 if value else 0
        values.append(value)

    conn = _conn()
    try:
        old = conn.execute("SELECT * FROM kb_roles WHERE id = ?", (role_id,)).fetchone()
        if old is None:
            return False
        assignments = ", ".join(f"{c} = ?" for c in cols)
        conn.execute(
            f"UPDATE kb_roles SET {assignments}, updated_at = ? WHERE id = ?",
            (*values, _now(), role_id),
        )
        conn.commit()
        old_value = _dump({c: old[c] for c in cols})
    finally:
        conn.close()
    store.write_audit(
        _AUDIT_TYPE, role_id, "UPDATE",
        old_value=old_value,
        new_value=_dump(dict(zip(cols, values))),
    )
    return True


def delete_role(role_id: str) -> bool:
    """物理删除；kb_role_docs / kb_entity_perspectives 靠外键 CASCADE 一并清掉。"""
    conn = _conn()
    try:
        old = conn.execute("SELECT name, knowledge_scope FROM kb_roles WHERE id = ?", (role_id,)).fetchone()
        if old is None:
            return False
        conn.execute("DELETE FROM kb_roles WHERE id = ?", (role_id,))
        conn.commit()
        old_value = _dump({"name": old["name"], "knowledge_scope": old["knowledge_scope"]})
    finally:
        conn.close()
    store.write_audit(_AUDIT_TYPE, role_id, "DELETE", old_value=old_value)
    return True


# ── 白名单 / 可见性 ──


def list_role_docs(role_id: str) -> "list[str]":
    """该角色的白名单文档 id（排序输出，前端 diff 稳定）。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT doc_id FROM kb_role_docs WHERE role_id = ? ORDER BY doc_id", (role_id,)
        ).fetchall()
        return [r["doc_id"] for r in rows]
    finally:
        conn.close()


def set_role_docs(role_id: str, doc_ids: "list[str]") -> int:
    """整体替换白名单（先删后插，同一事务）。角色不存在或含未知文档抛 ValueError。"""
    ids = [str(d).strip() for d in (doc_ids or []) if str(d or "").strip()]
    conn = _conn()
    try:
        if conn.execute("SELECT 1 FROM kb_roles WHERE id = ?", (role_id,)).fetchone() is None:
            raise ValueError("角色不存在")
        old = list_role_docs(role_id)
        conn.execute("DELETE FROM kb_role_docs WHERE role_id = ?", (role_id,))
        try:
            conn.executemany(
                "INSERT OR IGNORE INTO kb_role_docs (role_id, doc_id) VALUES (?, ?)",
                [(role_id, d) for d in ids],
            )
        except sqlite3.IntegrityError as e:
            # 外键拒绝 = 传了不存在的 doc_id；整体回滚，旧的授权关系不能被半路清空
            conn.rollback()
            raise ValueError(f"白名单含不存在的文档: {e}") from e
        conn.commit()
    finally:
        conn.close()
    store.write_audit(
        _AUDIT_TYPE, role_id, "SET_DOCS",
        old_value=_dump(old), new_value=_dump(ids),
    )
    return len(ids)


def visible_documents(role_id: str, limit: int = 50, offset: int = 0) -> "list[dict[str, Any]]":
    """该角色当前可见的文档（scope + 白名单 + visibility 在 SQL 层一次裁剪）。

    scope 取不到 / 非法 / 角色不存在时 acl.load_role_scope 返回 'none'，
    这里随之恒空 —— 未知角色 fail-closed，绝不回落成「读全部」。
    """
    scope = acl.load_role_scope(role_id)
    clause, params = acl.visible_docs_clause(role_id, scope, table_alias="d")
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT d.id, d.title, d.source_type, d.status, d.visibility, d.author_role_id, "
            "d.chunk_count, d.created_at, d.updated_at FROM kb_documents d "
            f"WHERE 1=1 AND {clause} ORDER BY d.updated_at DESC, d.id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ── 从人格一次性复制 ──


def copy_from_persona(persona_id: str) -> "str | None":
    """只读 bot_personas 复制成一个知识角色，返回新角色 id；人格不存在返回 None。

    字段映射（只搬自由文本，枚举档位一律不搬，见 _PERSONA_COLUMNS）：
      name ← name      identity ← personality + background
      tone ← address_user      values_text ← likes_landmines
      style ← dialogue_samples
    """
    conn = _conn()
    try:
        row = conn.execute(
            f"SELECT {_PERSONA_COLUMNS} FROM bot_personas WHERE id = ?", (persona_id,)
        ).fetchone()
    except sqlite3.Error as e:
        # cKunBot 域的表还没建（bot 能力未启用）：复制取消并留日志，不去建表、
        # 不 import bot 域 —— 知识层对 bot 只有这一次只读接触。
        logger.warning("读取 bot_personas 失败，复制角色取消: %s", e)
        return None
    finally:
        conn.close()
    if row is None:
        return None

    identity = "\n\n".join(
        part.strip() for part in (row["personality"], row["background"]) if str(part or "").strip()
    )
    name = str(row["name"] or "").strip() or f"角色 {str(persona_id)[:8]}"
    return create_role(
        name=name,
        identity=identity,
        tone=str(row["address_user"] or ""),
        values_text=str(row["likes_landmines"] or ""),
        style=str(row["dialogue_samples"] or ""),
        knowledge_scope=acl.SCOPE_ALL,
        source_persona_id=persona_id,
        reason=f"from_persona:{persona_id}",
    )


# ── 实体视角（站在什么视角看这个实体）──


def list_perspectives(
    entity_id: "str | None" = None,
    role_id: "str | None" = None,
    limit: int = 50,
    offset: int = 0,
) -> "list[dict[str, Any]]":
    """实体视角列表（带 role_name，图谱着色与实体详情面板共用）。"""
    conds: list[str] = []
    params: list[Any] = []
    if entity_id:
        conds.append("p.entity_id = ?")
        params.append(entity_id)
    if role_id:
        conds.append("p.role_id = ?")
        params.append(role_id)
    where = "".join(f" AND {c}" for c in conds)
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT p.entity_id, p.role_id, p.stance, p.weight, r.name AS role_name "
            "FROM kb_entity_perspectives p LEFT JOIN kb_roles r ON r.id = p.role_id "
            f"WHERE 1=1{where} ORDER BY p.entity_id, p.role_id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def set_perspective(entity_id: str, role_id: str, stance: str, weight: float = 1.0) -> None:
    """写/改一个视角（UPSERT）；实体或角色不存在时外键拒绝 → ValueError。"""
    conn = _conn()
    try:
        old = conn.execute(
            "SELECT stance, weight FROM kb_entity_perspectives WHERE entity_id = ? AND role_id = ?",
            (entity_id, role_id),
        ).fetchone()
        try:
            conn.execute(
                "INSERT INTO kb_entity_perspectives (entity_id, role_id, stance, weight) "
                "VALUES (?,?,?,?) ON CONFLICT(entity_id, role_id) DO UPDATE SET "
                "stance = excluded.stance, weight = excluded.weight",
                (entity_id, role_id, stance or "", float(weight)),
            )
        except sqlite3.IntegrityError as e:
            conn.rollback()
            raise ValueError(f"实体或角色不存在: {e}") from e
        conn.commit()
    finally:
        conn.close()
    store.write_audit(
        _AUDIT_TYPE, f"{entity_id}:{role_id}", "SET_PERSPECTIVE",
        old_value=_dump(dict(old)) if old else None,
        new_value=_dump({"stance": stance or "", "weight": float(weight)}),
    )


def delete_perspective(entity_id: str, role_id: str) -> bool:
    conn = _conn()
    try:
        cur = conn.execute(
            "DELETE FROM kb_entity_perspectives WHERE entity_id = ? AND role_id = ?",
            (entity_id, role_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
