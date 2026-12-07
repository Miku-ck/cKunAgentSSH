"""知识图谱存储访问层（kb_entities / kb_relations / kb_mentions / kb_relation_evidence /
kb_entity_perspectives / kb_audit）。与 `store.py` 同风格：线程本地连接池、参数绑定 SQL、
写操作显式 commit、finally close()。只做**确定性**读写与消歧（归一化键冲突合并、别名去重、
mentions/relations 改挂、相似实体建议），**一次模型都不调**；模型判别在 `graph_extract.py`。
可见性裁剪由调用方把 `acl.visible_docs_clause` 的片段当 `acl_sql` / `acl_params` 传进来。

同一实体重复抽取是常态（多批次、多文档、job 重试），幂等靠三处：mentions 走
`INSERT OR IGNORE` 且只有新插入的行才给 `mention_count` 加数；关系的 `evidence_count`
按证据实际行数重算而非累加；`weight` / `confidence` 取 MAX。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from collections import Counter
from typing import Any

from db import _conn as _conn_mod
from db._util import _new_id, _now

logger = logging.getLogger(__name__)

# 第三道闸（规模级）：超限显式抛 GraphScaleError，绝不静默丢弃候选。
MAX_ENTITIES = 5000
MAX_RELATIONS = 20000

STATUS_ACTIVE = "active"
STATUS_PENDING = "pending"
STATUS_MERGED = "merged"
STATUS_REJECTED = "rejected"

ACTION_MERGE = "MERGE"
ACTION_UPDATE = "UPDATE"
ACTION_REJECT = "REJECT"
ACTION_SUGGEST_MERGE = "SUGGEST_MERGE"

# 相似实体建议阈值：chunk 集合 Jaccard ≥ 0.8 且同 type。只建议、不自动合并。
SUGGEST_JACCARD = 0.8
_SUGGEST_SCAN_LIMIT = 500
_SUGGEST_PAIR_CAP = 20000

# 归一化键：NFKC + lower + 去空白与标点（下划线也算标点，否则 `kube_system` 与
# `kube-system` 会落到两个实体上）。
_NORM_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)

_ENTITY_TYPE_DEFAULT = "concept"
# 实体类型取值域（prompt 契约、写入校验、API 校验共用一份）。
ENTITY_TYPES: tuple[str, ...] = (
    "person", "org", "product", "host", "concept", "command", "config",
)


class GraphScaleError(RuntimeError):
    """图谱规模闸触发：实体或关系总数触顶。调用方必须显式报错，不得降级丢弃。"""


def _conn():
    return _conn_mod._get_conn()


def norm_key(name: str) -> str:
    """消歧主键：`NFKC(name).lower()` 去掉全部空白与标点。"""
    return _NORM_STRIP_RE.sub("", unicodedata.normalize("NFKC", str(name or "")).lower())


def _load_aliases(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(a) for a in raw]
    try:
        parsed = json.loads(raw or "[]")
    except (TypeError, ValueError):
        logger.warning("kb_entities.aliases 不是合法 JSON，按空列表处理: %r", raw)
        return []
    return [str(a) for a in parsed] if isinstance(parsed, list) else []


def _merge_aliases(existing: list[str], extra: list[str], exclude_name: str = "") -> list[str]:
    """别名合并去重：按 norm_key 去重（`Nginx.conf` 与 `nginx.conf` 只留一个）。"""
    skip = norm_key(exclude_name)
    out: list[str] = []
    seen: set[str] = set()
    for raw in (*existing, *extra):
        text = str(raw or "").strip()
        key = norm_key(text)
        if not key or key == skip or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _clamp_confidence(value: Any) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        logger.warning("置信度 %r 不是数字，按 0.5 处理", value)
        return 0.5
    return max(0.0, min(1.0, num))


def _entity_public(row) -> dict[str, Any]:
    d = dict(row)
    d.pop("norm_key", None)
    d["aliases"] = _load_aliases(d.get("aliases"))
    return d


def _relation_public(row) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": d["id"],
        "src_id": d["src_id"],
        "dst_id": d["dst_id"],
        "rel_type": d["rel_type"],
        "weight": float(d.get("weight") or 0.0),
        "confidence": float(d.get("confidence") or 0.0),
        "evidence_count": int(d.get("evidence_count") or 0),
        "status": d.get("status") or STATUS_ACTIVE,
    }


def _audit(conn, entity_type: str, entity_id: str, action: str, actor: str = "user",
           old_value: "str | None" = None, new_value: "str | None" = None,
           reason: str = "") -> None:
    """写 kb_audit。刻意内联而不走 `store.write_audit`：后者自带连接与 commit，而合并 / 改挂
    必须在同一事务里完成 —— 事务先提交、审计后写，审计一旦失败就是「合并已生效但无痕」。
    """
    conn.execute(
        "INSERT INTO kb_audit (entity_type, entity_id, action, actor, old_value, new_value, "
        "reason, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (entity_type, entity_id, action, actor, old_value, new_value, reason[:300], _now()),
    )


def _visible_entity_clause(acl_sql: str) -> str:
    """实体可见性：至少有一条落在可见文档里的 mention。`acl.visible_docs_clause` 返回的片段
    不含前导 `AND`（顶层是若干括号组的 AND），这里自己补 ` AND ` 再拼进子查询的 WHERE。
    """
    if not acl_sql:
        return ""
    return (
        " AND EXISTS (SELECT 1 FROM kb_mentions m JOIN kb_documents d ON d.id = m.doc_id "
        f"WHERE m.entity_id = e.id AND {acl_sql})"
    )


def _visible_relation_clause(acl_sql: str) -> str:
    """关系可见性：至少有一条落在可见文档里的证据。"""
    if not acl_sql:
        return ""
    return (
        " AND EXISTS (SELECT 1 FROM kb_relation_evidence ev "
        "JOIN kb_chunks c ON c.id = ev.chunk_id JOIN kb_documents d ON d.id = c.doc_id "
        f"WHERE ev.relation_id = r.id AND {acl_sql})"
    )


# ── 写：实体 / 提及 / 关系 / 证据 ──


def upsert_entity(name: str, type: str = _ENTITY_TYPE_DEFAULT,
                  aliases: "list[str] | tuple[str, ...]" = (), confidence: float = 0.5,
                  mention_count: int = 0) -> str:
    """按 norm_key 确定性合并写入实体，返回实体 id（已存在则复用原 id）。冲突时：
    `mention_count += 入参`、`aliases` 取合并去重、`confidence` 取 MAX、`type` 只在原值是
    缺省 'concept' 时被更具体的类型覆盖、`status` 保持原样（驳回过的实体不该被抽取复活）。
    """
    key = norm_key(name)
    if not key:
        raise ValueError("实体名归一化后为空，拒绝入库")
    etype = (str(type or "").strip()) or _ENTITY_TYPE_DEFAULT
    conf = _clamp_confidence(confidence)
    now = _now()
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT id, aliases FROM kb_entities WHERE norm_key = ?", (key,)
        ).fetchone()
        merged = _merge_aliases(_load_aliases(row["aliases"]) if row else [], list(aliases), name)
        if row is None:
            total = conn.execute("SELECT COUNT(*) AS n FROM kb_entities").fetchone()["n"]
            if int(total) >= MAX_ENTITIES:
                raise GraphScaleError(
                    f"实体总数已达上限 {MAX_ENTITIES}，拒绝新增实体「{name}」"
                )
        conn.execute(
            "INSERT INTO kb_entities (id, name, norm_key, type, aliases, mention_count, "
            "confidence, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(norm_key) DO UPDATE SET "
            "mention_count = kb_entities.mention_count + excluded.mention_count, "
            "aliases = excluded.aliases, "
            "type = CASE WHEN kb_entities.type = ? THEN excluded.type ELSE kb_entities.type END, "
            "confidence = MAX(kb_entities.confidence, excluded.confidence), "
            "updated_at = excluded.updated_at",
            (
                f"ke-{_new_id()}", str(name).strip(), key, etype,
                json.dumps(merged, ensure_ascii=False), max(0, int(mention_count)), conf,
                STATUS_ACTIVE, now, now, _ENTITY_TYPE_DEFAULT,
            ),
        )
        out = conn.execute("SELECT id FROM kb_entities WHERE norm_key = ?", (key,)).fetchone()
        conn.commit()
        return out["id"]
    finally:
        conn.close()


def add_mentions(entity_id: str, rows: "list[dict[str, Any]]") -> int:
    """写实体提及；返回**新插入**行数并同步累加 mention_count（重放不翻倍）。"""
    if not rows:
        return 0
    conn = _conn()
    try:
        inserted = 0
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO kb_mentions (entity_id, chunk_id, doc_id, surface, offset) "
                "VALUES (?,?,?,?,?)",
                (
                    entity_id, r["chunk_id"], r.get("doc_id") or "",
                    str(r.get("surface") or ""), int(r.get("offset") or 0),
                ),
            )
            inserted += cur.rowcount
        if inserted:
            conn.execute(
                "UPDATE kb_entities SET mention_count = mention_count + ?, updated_at = ? "
                "WHERE id = ?",
                (inserted, _now(), entity_id),
            )
        conn.commit()
        return inserted
    finally:
        conn.close()


def upsert_relation(src_id: str, dst_id: str, rel_type: str,
                    weight: float = 0.0, confidence: float = 0.5) -> str:
    """按 UNIQUE(src_id,dst_id,rel_type) 合并关系，返回关系 id。"""
    rtype = str(rel_type or "").strip()[:60]
    if not rtype:
        raise ValueError("关系类型为空，拒绝入库")
    conf = _clamp_confidence(confidence)
    now = _now()
    conn = _conn()
    try:
        exists = conn.execute(
            "SELECT id FROM kb_relations WHERE src_id = ? AND dst_id = ? AND rel_type = ?",
            (src_id, dst_id, rtype),
        ).fetchone()
        if exists is None:
            total = conn.execute("SELECT COUNT(*) AS n FROM kb_relations").fetchone()["n"]
            if int(total) >= MAX_RELATIONS:
                raise GraphScaleError(
                    f"关系总数已达上限 {MAX_RELATIONS}，拒绝新增关系 {src_id} -{rtype}-> {dst_id}"
                )
        conn.execute(
            "INSERT INTO kb_relations (id, src_id, dst_id, rel_type, weight, confidence, "
            "evidence_count, status, created_at, updated_at) VALUES (?,?,?,?,?,?,0,?,?,?) "
            "ON CONFLICT(src_id, dst_id, rel_type) DO UPDATE SET "
            "weight = MAX(kb_relations.weight, excluded.weight), "
            "confidence = MAX(kb_relations.confidence, excluded.confidence), "
            "updated_at = excluded.updated_at",
            (
                f"kr-{_new_id()}", src_id, dst_id, rtype, float(weight or 0.0), conf,
                STATUS_ACTIVE, now, now,
            ),
        )
        out = conn.execute(
            "SELECT id FROM kb_relations WHERE src_id = ? AND dst_id = ? AND rel_type = ?",
            (src_id, dst_id, rtype),
        ).fetchone()
        conn.commit()
        return out["id"]
    finally:
        conn.close()


def add_relation_evidence(relation_id: str, rows: "list[dict[str, Any]]") -> int:
    """写关系证据；返回新插入行数，并把 evidence_count 重算成实际行数（幂等）。"""
    if not rows:
        return 0
    conn = _conn()
    try:
        inserted = 0
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO kb_relation_evidence (relation_id, chunk_id, snippet, "
                "confidence) VALUES (?,?,?,?)",
                (
                    relation_id, r["chunk_id"], str(r.get("snippet") or "")[:400],
                    _clamp_confidence(r.get("confidence", 0.5)),
                ),
            )
            inserted += cur.rowcount
        if inserted:
            conn.execute(
                "UPDATE kb_relations SET evidence_count = (SELECT COUNT(*) FROM "
                "kb_relation_evidence WHERE relation_id = ?), updated_at = ? WHERE id = ?",
                (relation_id, _now(), relation_id),
            )
        conn.commit()
        return inserted
    finally:
        conn.close()


# ── 读 ──


def get_entity(entity_id: str) -> "dict[str, Any] | None":
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM kb_entities WHERE id = ?", (entity_id,)).fetchone()
        return _entity_public(row) if row else None
    finally:
        conn.close()


def get_relation(relation_id: str) -> "dict[str, Any] | None":
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM kb_relations WHERE id = ?", (relation_id,)).fetchone()
        return _relation_public(row) if row else None
    finally:
        conn.close()


def list_entities(q: "str | None" = None, status: "str | None" = None, limit: int = 50,
                  offset: int = 0, acl_sql: str = "",
                  acl_params: tuple = ()) -> "list[dict[str, Any]]":
    conds = ["1=1"]
    params: list[Any] = []
    if status:
        conds.append("e.status = ?")
        params.append(status)
    if q:
        conds.append("(e.name LIKE ? OR e.aliases LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    sql = (
        f"SELECT e.* FROM kb_entities e WHERE {' AND '.join(conds)}"
        f"{_visible_entity_clause(acl_sql)} "
        "ORDER BY e.mention_count DESC, e.id LIMIT ? OFFSET ?"
    )
    conn = _conn()
    try:
        rows = conn.execute(sql, (*params, *acl_params, limit, offset)).fetchall()
        return [_entity_public(r) for r in rows]
    finally:
        conn.close()


def entity_mentions(entity_id: str, limit: int = 50) -> "list[dict[str, Any]]":
    """实体的出处切片（溯源用）：offset 是 surface 在切片正文里的起始下标。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT m.chunk_id AS chunk_id, m.surface AS surface, m.offset AS offset, "
            "m.doc_id AS doc_id, c.heading AS heading, c.char_start AS char_start, "
            "c.char_end AS char_end, (c.embedding IS NOT NULL) AS has_embedding "
            "FROM kb_mentions m JOIN kb_chunks c ON c.id = m.chunk_id "
            "WHERE m.entity_id = ? ORDER BY m.id LIMIT ?",
            (entity_id, limit),
        ).fetchall()
        return [{**dict(r), "has_embedding": bool(r["has_embedding"])} for r in rows]
    finally:
        conn.close()


def entity_relations(entity_id: str, limit: int = 200) -> "list[dict[str, Any]]":
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM kb_relations WHERE src_id = ? OR dst_id = ? "
            "ORDER BY weight DESC, id LIMIT ?",
            (entity_id, entity_id, limit),
        ).fetchall()
        return [_relation_public(r) for r in rows]
    finally:
        conn.close()


def entity_perspectives(entity_id: str) -> "list[dict[str, Any]]":
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT p.role_id AS role_id, r.name AS role_name, p.stance AS stance, "
            "p.weight AS weight FROM kb_entity_perspectives p "
            "JOIN kb_roles r ON r.id = p.role_id WHERE p.entity_id = ? "
            "ORDER BY p.weight DESC, p.role_id",
            (entity_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def list_audit(entity_type: "str | None" = None, entity_id: "str | None" = None,
               limit: int = 50) -> "list[dict[str, Any]]":
    conds = ["1=1"]
    params: list[Any] = []
    if entity_type:
        conds.append("entity_type = ?")
        params.append(entity_type)
    if entity_id:
        conds.append("entity_id = ?")
        params.append(entity_id)
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT entity_type, entity_id, action, actor, old_value, new_value, reason, "
            f"created_at FROM kb_audit WHERE {' AND '.join(conds)} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def list_relations(status: "str | None" = None, q: "str | None" = None, limit: int = 50,
                   offset: int = 0, acl_sql: str = "",
                   acl_params: tuple = ()) -> "list[dict[str, Any]]":
    conds = ["1=1"]
    params: list[Any] = []
    if status:
        conds.append("r.status = ?")
        params.append(status)
    if q:
        conds.append("r.rel_type LIKE ?")
        params.append(f"%{q}%")
    sql = (
        f"SELECT r.* FROM kb_relations r WHERE {' AND '.join(conds)}"
        f"{_visible_relation_clause(acl_sql)} "
        "ORDER BY r.weight DESC, r.id LIMIT ? OFFSET ?"
    )
    conn = _conn()
    try:
        rows = conn.execute(sql, (*params, *acl_params, limit, offset)).fetchall()
        return [_relation_public(r) for r in rows]
    finally:
        conn.close()


def relation_evidence(relation_id: str, limit: int = 50) -> "list[dict[str, Any]]":
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT ev.chunk_id AS chunk_id, ev.snippet AS snippet, ev.confidence AS confidence, "
            "c.doc_id AS doc_id, c.heading AS heading, c.char_start AS char_start, "
            "c.char_end AS char_end, (c.embedding IS NOT NULL) AS has_embedding "
            "FROM kb_relation_evidence ev JOIN kb_chunks c ON c.id = ev.chunk_id "
            "WHERE ev.relation_id = ? ORDER BY ev.id LIMIT ?",
            (relation_id, limit),
        ).fetchall()
        return [{**dict(r), "has_embedding": bool(r["has_embedding"])} for r in rows]
    finally:
        conn.close()


def graph(hops: int = 1, limit: int = 200, acl_sql: str = "", acl_params: tuple = ()) -> dict:
    """角色可见范围内的图谱子图：`hops` 从 mention_count 最高的种子实体向外扩。实体要有一条
    可见 mention、关系要有一条可见证据；merged / rejected 是墓碑，不进图。
    """
    conn = _conn()
    try:
        seeds = conn.execute(
            "SELECT e.id FROM kb_entities e WHERE e.status IN (?,?)"
            f"{_visible_entity_clause(acl_sql)} "
            "ORDER BY e.mention_count DESC, e.id LIMIT ?",
            (STATUS_ACTIVE, STATUS_PENDING, *acl_params, limit),
        ).fetchall()
        ids: set[str] = {r["id"] for r in seeds}
        frontier = list(ids)
        for _ in range(max(0, int(hops))):
            if not frontier or len(ids) >= limit:
                break
            ph = ",".join("?" * len(frontier))
            rels = conn.execute(
                "SELECT r.src_id AS src_id, r.dst_id AS dst_id FROM kb_relations r "
                "WHERE r.status IN (?,?) AND (r.src_id IN (" + ph + ") OR r.dst_id IN (" + ph + "))"
                f"{_visible_relation_clause(acl_sql)} "
                "ORDER BY r.weight DESC, r.id LIMIT ?",
                (STATUS_ACTIVE, STATUS_PENDING, *frontier, *frontier, *acl_params, limit),
            ).fetchall()
            cand = {eid for r in rels for eid in (r["src_id"], r["dst_id"])
                    if eid not in ids}
            if not cand:
                break
            ph2 = ",".join("?" * len(cand))
            visible = {
                r["id"]
                for r in conn.execute(
                    "SELECT e.id FROM kb_entities e WHERE e.id IN (" + ph2 + ") "
                    "AND e.status IN (?,?)" + _visible_entity_clause(acl_sql),
                    (*cand, STATUS_ACTIVE, STATUS_PENDING, *acl_params),
                ).fetchall()
            }
            frontier = sorted(visible)[: max(0, limit - len(ids))]
            ids.update(frontier)

        if not ids:
            return {"entities": [], "relations": []}
        ph = ",".join("?" * len(ids))
        ent_rows = conn.execute(
            "SELECT e.* FROM kb_entities e WHERE e.id IN (" + ph + ") "
            "ORDER BY e.mention_count DESC, e.id",
            tuple(ids),
        ).fetchall()
        rel_rows = conn.execute(
            "SELECT r.* FROM kb_relations r WHERE r.status IN (?,?) AND r.src_id IN (" + ph + ") "
            "AND r.dst_id IN (" + ph + ")" + _visible_relation_clause(acl_sql)
            + " ORDER BY r.weight DESC, r.id",
            (STATUS_ACTIVE, STATUS_PENDING, *ids, *ids, *acl_params),
        ).fetchall()
        return {
            "entities": [_entity_public(r) for r in ent_rows],
            "relations": [_relation_public(r) for r in rel_rows],
        }
    finally:
        conn.close()


# ── 人工校正 ──


def update_entity(entity_id: str, *, name: "str | None" = None, type: "str | None" = None,
                  aliases: "list[str] | None" = None, actor: str = "user",
                  reason: str = "") -> bool:
    """改 name / type / aliases；每改一项写一行 kb_audit。行不存在返回 False。"""
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM kb_entities WHERE id = ?", (entity_id,)).fetchone()
        if row is None:
            return False
        sets: list[str] = []
        params: list[Any] = []
        if name is not None:
            clean = str(name).strip()
            key = norm_key(clean)
            if not key:
                raise ValueError("实体名归一化后为空")
            clash = conn.execute(
                "SELECT id FROM kb_entities WHERE norm_key = ? AND id != ?", (key, entity_id)
            ).fetchone()
            if clash is not None:
                raise ValueError(f"改名后与已有实体 {clash['id']} 归一化键冲突")
            sets.extend(["name = ?", "norm_key = ?"])
            params.extend([clean, key])
            _audit(conn, "entity", entity_id, ACTION_UPDATE, actor,
                   old_value=json.dumps({"name": row["name"]}, ensure_ascii=False),
                   new_value=json.dumps({"name": clean}, ensure_ascii=False), reason=reason)
        if type is not None:
            etype = str(type).strip() or _ENTITY_TYPE_DEFAULT
            sets.append("type = ?")
            params.append(etype)
            _audit(conn, "entity", entity_id, ACTION_UPDATE, actor,
                   old_value=json.dumps({"type": row["type"]}, ensure_ascii=False),
                   new_value=json.dumps({"type": etype}, ensure_ascii=False), reason=reason)
        if aliases is not None:
            merged = _merge_aliases([], [str(a) for a in aliases],
                                    str(name).strip() if name is not None else row["name"])
            sets.append("aliases = ?")
            params.append(json.dumps(merged, ensure_ascii=False))
            _audit(conn, "entity", entity_id, ACTION_UPDATE, actor,
                   old_value=json.dumps({"aliases": _load_aliases(row["aliases"])},
                                        ensure_ascii=False),
                   new_value=json.dumps({"aliases": merged}, ensure_ascii=False), reason=reason)
        if not sets:
            return True
        conn.execute(
            f"UPDATE kb_entities SET {', '.join(sets)}, updated_at = ? WHERE id = ?",
            (*params, _now(), entity_id),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def merge_entities(src_id: str, target_id: str, actor: str = "user", reason: str = "") -> dict:
    """人工合并：src 作废（status='merged'），mentions / relations / 视角全部改挂到 target。
    单事务完成（含 kb_audit），任何一步失败整体回滚 —— 半截生效比不生效难查得多。
    """
    if not src_id or not target_id or src_id == target_id:
        raise ValueError("源实体与目标实体必须不同")
    conn = _conn()
    try:
        src = conn.execute("SELECT * FROM kb_entities WHERE id = ?", (src_id,)).fetchone()
        dst = conn.execute("SELECT * FROM kb_entities WHERE id = ?", (target_id,)).fetchone()
        if src is None or dst is None:
            raise LookupError("源实体或目标实体不存在")
        if src["status"] == STATUS_MERGED:
            raise ValueError(f"实体 {src_id} 已合并到 {src['merged_into']}")
        now = _now()

        moved_mentions = conn.execute(
            "INSERT OR IGNORE INTO kb_mentions (entity_id, chunk_id, doc_id, surface, offset, "
            "weight) SELECT ?, chunk_id, doc_id, surface, offset, weight FROM kb_mentions "
            "WHERE entity_id = ?",
            (target_id, src_id),
        ).rowcount
        conn.execute("DELETE FROM kb_mentions WHERE entity_id = ?", (src_id,))

        merged_relations = 0
        dropped_relations = 0
        for rel in conn.execute(
            "SELECT * FROM kb_relations WHERE src_id = ? OR dst_id = ?", (src_id, src_id)
        ).fetchall():
            nsrc = target_id if rel["src_id"] == src_id else rel["src_id"]
            ndst = target_id if rel["dst_id"] == src_id else rel["dst_id"]
            if nsrc == ndst:
                # 两端都指向被合并实体 → 合并后是自环，无意义；证据随 CASCADE 一起没。
                conn.execute("DELETE FROM kb_relations WHERE id = ?", (rel["id"],))
                dropped_relations += 1
                continue
            exist = conn.execute(
                "SELECT id FROM kb_relations WHERE src_id = ? AND dst_id = ? AND rel_type = ?",
                (nsrc, ndst, rel["rel_type"]),
            ).fetchone()
            if exist is None:
                conn.execute(
                    "UPDATE kb_relations SET src_id = ?, dst_id = ?, updated_at = ? WHERE id = ?",
                    (nsrc, ndst, now, rel["id"]),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO kb_relation_evidence (relation_id, chunk_id, snippet, "
                    "confidence) SELECT ?, chunk_id, snippet, confidence FROM "
                    "kb_relation_evidence WHERE relation_id = ?",
                    (exist["id"], rel["id"]),
                )
                conn.execute(
                    "UPDATE kb_relations SET weight = MAX(weight, ?), confidence = MAX(confidence, ?), "
                    "evidence_count = (SELECT COUNT(*) FROM kb_relation_evidence WHERE relation_id = ?), "
                    "updated_at = ? WHERE id = ?",
                    (rel["weight"], rel["confidence"], exist["id"], now, exist["id"]),
                )
                conn.execute("DELETE FROM kb_relations WHERE id = ?", (rel["id"],))
            merged_relations += 1

        conn.execute(
            "INSERT OR IGNORE INTO kb_entity_perspectives (entity_id, role_id, stance, weight) "
            "SELECT ?, role_id, stance, weight FROM kb_entity_perspectives WHERE entity_id = ?",
            (target_id, src_id),
        )
        conn.execute("DELETE FROM kb_entity_perspectives WHERE entity_id = ?", (src_id,))

        aliases = _merge_aliases(
            _load_aliases(dst["aliases"]),
            [src["name"], *_load_aliases(src["aliases"])],
            dst["name"],
        )
        conn.execute(
            "UPDATE kb_entities SET mention_count = (SELECT COUNT(*) FROM kb_mentions "
            "WHERE entity_id = ?), aliases = ?, merged_into = NULL, updated_at = ? WHERE id = ?",
            (target_id, json.dumps(aliases, ensure_ascii=False), now, target_id),
        )
        conn.execute(
            "UPDATE kb_entities SET status = ?, merged_into = ?, mention_count = 0, "
            "updated_at = ? WHERE id = ?",
            (STATUS_MERGED, target_id, now, src_id),
        )
        _audit(conn, "entity", src_id, ACTION_MERGE, actor,
               old_value=json.dumps({"name": src["name"], "status": src["status"]},
                                    ensure_ascii=False),
               new_value=target_id, reason=reason or f"merge into {target_id}")
        conn.commit()
        return {
            "src_id": src_id,
            "target_id": target_id,
            "mentions_moved": int(moved_mentions),
            "relations_moved": merged_relations,
            "relations_dropped": dropped_relations,
        }
    except sqlite3.Error:
        conn.rollback()
        raise
    finally:
        conn.close()


def _set_status(entity_type: str, row_id: str, status: str, actor: str, reason: str) -> bool:
    table = "kb_relations" if entity_type == "relation" else "kb_entities"
    conn = _conn()
    try:
        row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        if row is None:
            return False
        conn.execute(
            f"UPDATE {table} SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), row_id),
        )
        _audit(conn, entity_type, row_id, ACTION_REJECT, actor,
               old_value=str(row["status"]), new_value=status, reason=reason)
        conn.commit()
        return True
    finally:
        conn.close()


def reject_entity(entity_id: str, actor: str = "user", reason: str = "") -> bool:
    """驳回 = status='rejected'，不物理删（审计链与外键证据都留着）。"""
    return _set_status("entity", entity_id, STATUS_REJECTED, actor, reason)


def reject_relation(relation_id: str, actor: str = "user", reason: str = "") -> bool:
    return _set_status("relation", relation_id, STATUS_REJECTED, actor, reason)


def suggest_merges(threshold: float = SUGGEST_JACCARD) -> "list[dict[str, Any]]":
    """相似实体建议：同 type 且 chunk 集合 Jaccard ≥ 阈值 → 弱方 status='pending' +
    merged_into 指向强方。**只建议不合并**，人工确认走 `merge_entities`。
    """
    conn = _conn()
    try:
        ents = conn.execute(
            "SELECT id, name, type, status, mention_count FROM kb_entities "
            "WHERE status IN (?,?) ORDER BY mention_count DESC, id LIMIT ?",
            (STATUS_ACTIVE, STATUS_PENDING, _SUGGEST_SCAN_LIMIT),
        ).fetchall()
        if len(ents) < 2:
            return []
        meta = {r["id"]: dict(r) for r in ents}
        ids = list(meta)
        ph = ",".join("?" * len(ids))
        chunks_of: dict[str, set[str]] = {i: set() for i in ids}
        for r in conn.execute(
            f"SELECT entity_id, chunk_id FROM kb_mentions WHERE entity_id IN ({ph})", ids
        ):
            chunks_of[r["entity_id"]].add(r["chunk_id"])

        inverted: dict[str, list[str]] = {}
        for eid, cset in chunks_of.items():
            for cid in cset:
                inverted.setdefault(cid, []).append(eid)
        cooc: Counter[tuple[str, str]] = Counter()
        for members in inverted.values():
            ordered = sorted(members)
            for i, a in enumerate(ordered):
                for b in ordered[i + 1:]:
                    cooc[(a, b)] += 1
        if len(cooc) > _SUGGEST_PAIR_CAP:
            logger.warning(
                "相似实体候选对 %d 超过评估上限 %d，剩余部分本轮不评估",
                len(cooc), _SUGGEST_PAIR_CAP,
            )

        best: dict[str, tuple[float, str]] = {}
        for (a, b), n in cooc.most_common(_SUGGEST_PAIR_CAP):
            if meta[a]["type"] != meta[b]["type"]:
                continue
            union = len(chunks_of[a]) + len(chunks_of[b]) - n
            if union <= 0:
                continue
            score = n / union
            if score < threshold:
                continue
            weak, strong = (a, b) if (
                meta[a]["mention_count"], a
            ) < (meta[b]["mention_count"], b) else (b, a)
            prev = best.get(weak)
            if prev is None or score > prev[0]:
                best[weak] = (score, strong)

        suggestions: list[dict[str, Any]] = []
        now = _now()
        for weak, (score, strong) in sorted(best.items()):
            if meta[weak]["status"] != STATUS_ACTIVE:
                continue
            conn.execute(
                "UPDATE kb_entities SET status = ?, merged_into = ?, updated_at = ? WHERE id = ?",
                (STATUS_PENDING, strong, now, weak),
            )
            _audit(conn, "entity", weak, ACTION_SUGGEST_MERGE, actor="rule",
                   old_value=STATUS_ACTIVE, new_value=strong,
                   reason=f"jaccard={score:.3f}")
            suggestions.append(
                {"src_id": weak, "target_id": strong, "jaccard": round(score, 4)}
            )
        conn.commit()
        return suggestions
    finally:
        conn.close()


def counts() -> dict:
    """实体 / 关系总数（规模闸的观测面，路由与测试用）。"""
    conn = _conn()
    try:
        ents = conn.execute("SELECT COUNT(*) AS n FROM kb_entities").fetchone()["n"]
        rels = conn.execute("SELECT COUNT(*) AS n FROM kb_relations").fetchone()["n"]
        return {"entities": int(ents), "relations": int(rels)}
    finally:
        conn.close()
