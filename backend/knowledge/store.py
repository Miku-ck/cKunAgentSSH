"""知识库存储访问层（kb_* 全域，同步、全部 SQL 参数绑定）。

与 agent/memory/mstore.py 同风格：线程本地连接池（db/_conn.py），每次调用取连接、
写操作显式 commit、finally 里 close()（连接池的 close 是 rollback-and-keep-alive）。

两条铁律：
1. **绝不写 `memories` 表**：mstore 的 trim_pools / decay_memories /
   retire_all_unpinned 三条 SQL 都不带 scope 条件，知识库数据进 memories 会被
   周期性淘汰误删。本模块只碰 kb_* 表（+ kb_chunk_fts / kb_chunk_vec 两个侧表）。
2. **检索命中只写 kb_chunks.hit_count / last_hit_at**，不写 memories.use_count。

ACL：所有涉及文档可见性的查询都留 `acl_sql` / `acl_params` 形参（Phase 4 的
knowledge/acl.py 会往里塞 SQL 片段），默认空串 = 不加约束。
"""
import json
import logging
import math
import sqlite3
from typing import Any

from agent.cost_tracker import estimate_tokens
from agent.memory.text import tokenize
from db import _conn as _conn_mod
from db._util import _new_id, _now
from db.knowledge_schema import FTS_FLAG_KEY

from . import kvec as _kvec

logger = logging.getLogger(__name__)

# 向量兜底扫描上限：sqlite-vec 不可用时全表余弦，单用户万级切片仍可接受；
# 超限只取最近的 3000 条（与 mstore 的 1000 同口径，但知识库切片更短更密）。
_VEC_SCAN_LIMIT = 3000
# 词重叠兜底（FTS5 不可用）的取样上限。
_OVERLAP_SCAN_LIMIT = 500

_fts_flag: "bool | None" = None

# update_document 允许改的列白名单（拼进 SQL 前必须逐个过这张表）
_DOC_UPDATABLE = frozenset({
    "title", "source_type", "source_ref", "mime", "lang", "byte_size",
    "content_hash", "content", "chunk_count", "status", "error",
    "visibility", "author_role_id",
})


def _conn():
    return _conn_mod._get_conn()


def reset_flags() -> None:
    """测试用：重置进程内可用性缓存（切库后必须重探）。"""
    global _fts_flag
    _fts_flag = None
    _kvec.reset_probe()


def fts_enabled(conn) -> bool:
    """kb_chunk_fts 是否可用（由 init_knowledge_schema 落在 app_settings 的标记决定）。"""
    global _fts_flag
    if _fts_flag is None:
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (FTS_FLAG_KEY,)
            ).fetchone()
            _fts_flag = bool(row and row[0] == "1")
        except sqlite3.Error as e:
            logger.debug("读知识库 FTS 标记失败，按不可用处理: %s", e)
            _fts_flag = False
    return _fts_flag


# ── 文档 ──


def create_document(
    *,
    source_type: str,
    title: str = "",
    source_ref: str = "",
    mime: str = "text/plain",
    lang: str = "zh",
    byte_size: int = 0,
    content_hash: str = "",
    content: str = "",
    status: str = "pending",
    visibility: str = "global",
    author_role_id: "str | None" = None,
    created_by: str = "user",
) -> str:
    """建文档行，返回 id。content 存原文（切片由 replace_chunks 落 kb_chunks）。"""
    did = f"kd-{_new_id()}"
    now = _now()
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO kb_documents (id, title, source_type, source_ref, mime, lang, "
            "byte_size, content_hash, content, status, visibility, author_role_id, "
            "created_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                did, title, source_type, source_ref, mime, lang, byte_size,
                content_hash, content, status, visibility, author_role_id,
                created_by, now, now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return did


def get_document(doc_id: str) -> "dict[str, Any] | None":
    """取单篇文档（含 content 原文）。"""
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM kb_documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_documents(
    status: "str | None" = None,
    role_id: "str | None" = None,
    q: "str | None" = None,
    limit: int = 50,
    offset: int = 0,
    acl_sql: str = "",
    acl_params: tuple = (),
) -> "list[dict[str, Any]]":
    """列表（不含 content 原文，列表页用不上；原文走 get_document）。

    role_id：只列该角色被授权的文档（kb_role_docs），不是 author_role_id。
    acl_sql / acl_params：附加可见性条件（片段里可引用 kb_documents.*）。
    """
    conds: list[str] = []
    params: list[Any] = []
    if status:
        conds.append("kb_documents.status = ?")
        params.append(status)
    if role_id:
        conds.append(
            "EXISTS (SELECT 1 FROM kb_role_docs rd "
            "WHERE rd.doc_id = kb_documents.id AND rd.role_id = ?)"
        )
        params.append(role_id)
    if q:
        conds.append("(kb_documents.title LIKE ? OR kb_documents.content LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    where = "".join(f" AND {c}" for c in conds)
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT kb_documents.id, kb_documents.title, kb_documents.source_type, "
            "kb_documents.source_ref, kb_documents.mime, kb_documents.lang, "
            "kb_documents.byte_size, kb_documents.content_hash, "
            "kb_documents.chunk_count, kb_documents.status, kb_documents.error, "
            "kb_documents.visibility, kb_documents.author_role_id, "
            "kb_documents.created_by, kb_documents.created_at, "
            "kb_documents.updated_at FROM kb_documents WHERE 1=1"
            f"{where}{acl_sql} ORDER BY kb_documents.updated_at DESC, kb_documents.id "
            "LIMIT ? OFFSET ?",
            (*params, *acl_params, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_document(doc_id: str, **fields: Any) -> bool:
    """按白名单列更新文档；未知列直接忽略（拼 SQL 前必须过白名单）。"""
    cols = [c for c in fields if c in _DOC_UPDATABLE]
    if not cols:
        return False
    assignments = ", ".join(f"{c} = ?" for c in cols)
    conn = _conn()
    try:
        cur = conn.execute(
            f"UPDATE kb_documents SET {assignments}, updated_at = ? WHERE id = ?",
            (*[fields[c] for c in cols], _now(), doc_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_document(doc_id: str) -> bool:
    """物理删除（kb_chunks / kb_mentions / kb_relation_evidence 靠 CASCADE 级联）。

    kb_chunk_fts 与 kb_chunk_vec 没有外键，必须手工清：残留行会让检索召回
    已删除的幽灵切片。
    """
    conn = _conn()
    try:
        old = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM kb_chunks WHERE doc_id = ?", (doc_id,)
            ).fetchall()
        ]
        for cid in old:
            _fts_delete(conn, cid)
            _kvec.vec_delete(conn, cid)
        cur = conn.execute("DELETE FROM kb_documents WHERE id = ?", (doc_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def find_document_by_hash(content_hash: str) -> "dict[str, Any] | None":
    """按内容哈希找已入库文档（去重用）。"""
    if not content_hash:
        return None
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT * FROM kb_documents WHERE content_hash = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (content_hash,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def mark_document_status(doc_id: str, status: str, error: str = "") -> bool:
    """文档状态流转（pending / ready / failed …），error 一并落库。"""
    conn = _conn()
    try:
        cur = conn.execute(
            "UPDATE kb_documents SET status = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, error, _now(), doc_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ── 切片 ──


def replace_chunks(doc_id: str, chunks: "list[dict[str, Any]]") -> "list[str]":
    """先删后插（同一事务），返回新切片 id 列表。

    旧切片的 FTS / vec 侧表行一并清掉。chunk_count 回写文档行。
    chunks 每项可选键：ord / heading / content / char_start / char_end /
    token_est / speaker_role_id；token_est 缺省按 estimate_tokens 估。
    """
    conn = _conn()
    try:
        old = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM kb_chunks WHERE doc_id = ?", (doc_id,)
            ).fetchall()
        ]
        for cid in old:
            _fts_delete(conn, cid)
            _kvec.vec_delete(conn, cid)
        conn.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))
        ids: list[str] = []
        for i, ch in enumerate(chunks):
            cid = f"kc-{_new_id()}"
            content = ch.get("content") or ""
            heading = ch.get("heading") or ""
            token_est = ch.get("token_est")
            if token_est is None:
                token_est = estimate_tokens(content)
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, heading, content, char_start, "
                "char_end, token_est, speaker_role_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    cid, doc_id, int(ch.get("ord", i)), heading, content,
                    int(ch.get("char_start") or 0), int(ch.get("char_end") or 0),
                    int(token_est), ch.get("speaker_role_id"), _now(),
                ),
            )
            _fts_sync(conn, cid, f"{heading} {content}")
            ids.append(cid)
        conn.execute(
            "UPDATE kb_documents SET chunk_count = ?, updated_at = ? WHERE id = ?",
            (len(ids), _now(), doc_id),
        )
        conn.commit()
        return ids
    finally:
        conn.close()


def _chunk_public(row) -> "dict[str, Any]":
    d = dict(row)
    d["has_embedding"] = d.pop("embedding", None) is not None
    return d


def list_chunks(
    doc_id: str,
    limit: int = 100,
    offset: int = 0,
    acl_sql: str = "",
    acl_params: tuple = (),
) -> "list[dict[str, Any]]":
    """按 ord 顺序列某文档的切片（embedding 以 has_embedding 布尔呈现，不回 BLOB）。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT c.* FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE c.doc_id = ?{acl_sql} ORDER BY c.ord, c.id LIMIT ? OFFSET ?",
            (doc_id, *acl_params, limit, offset),
        ).fetchall()
        return [_chunk_public(r) for r in rows]
    finally:
        conn.close()


def get_chunks(
    ids: "list[str]",
    acl_sql: str = "",
    acl_params: tuple = (),
) -> "list[dict[str, Any]]":
    """按给定 id 顺序批量取回（保持入参顺序，便于与检索得分对齐）。"""
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT c.* FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE c.id IN ({placeholders}){acl_sql}",
            (*ids, *acl_params),
        ).fetchall()
        row_map = {r["id"]: r for r in rows}
        return [_chunk_public(row_map[i]) for i in ids if i in row_map]
    finally:
        conn.close()


def mark_chunks_extracted(ids: "list[str]") -> int:
    """标记切片已完成图谱抽取（extracted_at 落时间戳，抽取管线据此跳过）。"""
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    conn = _conn()
    try:
        cur = conn.execute(
            f"UPDATE kb_chunks SET extracted_at = ? WHERE id IN ({placeholders})",
            (_now(), *ids),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def mark_chunks_hit(ids: "list[str]") -> int:
    """检索命中计数：kb_chunks.hit_count + 1、last_hit_at 落时间戳。

    刻意不写 memories.use_count —— 那是记忆域的淘汰/衰减输入，与知识库无关。
    """
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    conn = _conn()
    try:
        cur = conn.execute(
            "UPDATE kb_chunks SET hit_count = hit_count + 1, last_hit_at = ? "
            f"WHERE id IN ({placeholders})",
            (_now(), *ids),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def list_unextracted_chunks(
    limit: int = 50,
    acl_sql: str = "",
    acl_params: tuple = (),
) -> "list[dict[str, Any]]":
    """待抽取切片：extracted_at 为空且所属文档已 ready。

    只取 ready 文档：pending / failed 的文档正文可能是半截或报错文本，抽取成
    实体关系会污染图谱。
    """
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT c.* FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE c.extracted_at IS NULL AND d.status = 'ready'{acl_sql} "
            "ORDER BY c.created_at, c.id LIMIT ?",
            (*acl_params, limit),
        ).fetchall()
        return [_chunk_public(r) for r in rows]
    finally:
        conn.close()


# ── FTS ──


def _fts_sync(conn, chunk_id: str, text: str) -> None:
    """重建单条切片的 FTS 行（内容由写入侧 tokenize 重分词，侧表只存 cid + tok）。"""
    if not fts_enabled(conn):
        return
    conn.execute("DELETE FROM kb_chunk_fts WHERE cid = ?", (chunk_id,))
    toks = " ".join(tokenize(text))
    if toks:
        conn.execute("INSERT INTO kb_chunk_fts(cid, tok) VALUES(?, ?)", (chunk_id, toks))


def _fts_delete(conn, chunk_id: str) -> None:
    if not fts_enabled(conn):
        return
    try:
        conn.execute("DELETE FROM kb_chunk_fts WHERE cid = ?", (chunk_id,))
    except sqlite3.Error as e:
        logger.debug("删除 kb_chunk_fts 行失败（侧表可能未建）: %s", e)


def fts_hits(
    query: str,
    limit: int = 20,
    acl_sql: str = "",
    acl_params: tuple = (),
) -> "list[tuple[str, float]]":
    """FTS5 BM25 关键词路：返回 [(chunk_id, score)]，score = -bm25（越大越好）。

    FTS5 不可用或查询报错时退回 Python 词重叠打分（形状不变，融合层无感知）。
    """
    toks = tokenize(query)[:24]
    if not toks:
        return []
    conn = _conn()
    try:
        if not fts_enabled(conn):
            return _overlap_hits(conn, toks, limit, acl_sql, acl_params)
        match = " OR ".join(toks)
        try:
            rows = conn.execute(
                "SELECT f.cid AS cid, bm25(kb_chunk_fts) AS rank FROM kb_chunk_fts f "
                "JOIN kb_chunks c ON c.id = f.cid "
                "JOIN kb_documents d ON d.id = c.doc_id "
                f"WHERE f MATCH ?{acl_sql} ORDER BY rank LIMIT ?",
                (match, *acl_params, limit),
            ).fetchall()
            return [(r["cid"], -float(r["rank"])) for r in rows]
        except sqlite3.Error as e:
            logger.debug("知识库 FTS 查询失败，退回词重叠: %s", e)
            return _overlap_hits(conn, toks, limit, acl_sql, acl_params)
    finally:
        conn.close()


def _overlap_hits(conn, toks, limit: int, acl_sql: str, acl_params: tuple):
    rows = conn.execute(
        "SELECT c.id AS id, c.heading AS heading, c.content AS content "
        "FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id "
        f"WHERE 1=1{acl_sql} ORDER BY c.created_at DESC, c.id LIMIT ?",
        (*acl_params, _OVERLAP_SCAN_LIMIT),
    ).fetchall()
    tset = set(toks)
    scored: list[tuple[str, float]] = []
    for r in rows:
        docs = set(tokenize(f"{r['heading'] or ''} {r['content']}"))
        n = len(tset & docs)
        if n:
            scored.append((r["id"], n / len(tset)))
    scored.sort(key=lambda x: (-x[1], x[0]))
    return scored[:limit]


# ── 向量 ──


def set_chunk_embedding(chunk_id: str, blob: bytes, src: str = "") -> bool:
    """写切片 embedding BLOB（float32 LE，唯一事实源）+ 同步 vec 侧表。

    blob 为空（bytes()）表示清空向量（换模型/内容改动作废）。
    """
    conn = _conn()
    try:
        cur = conn.execute(
            "UPDATE kb_chunks SET embedding = ?, embedding_src = ? WHERE id = ?",
            (blob or None, src, chunk_id),
        )
        if cur.rowcount:
            if blob:
                _kvec.vec_upsert(conn, chunk_id, blob, len(blob) // 4)
            else:
                _kvec.vec_delete(conn, chunk_id)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _cosine(a: "list[float]", b: "list[float]") -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def vec_search(
    qblob: bytes,
    limit: int = 20,
    acl_sql: str = "",
    acl_params: tuple = (),
) -> "list[tuple[str, float]]":
    """向量路：sqlite-vec 可用走 KNN，否则 Python 全表余弦兜底。返回 [(chunk_id, cosine)]。

    qblob 为 pack_vec 后的 float32 LE BLOB（与 kb_chunks.embedding 同编码）。
    """
    if not qblob:
        return []
    qvec = _kvec.unpack_vec(qblob)
    dim = len(qvec)
    if dim == 0:
        return []
    conn = _conn()
    try:
        knn = _kvec.vec_knn(conn, qblob, limit * 3)
        if knn is not None:
            ids = [cid for cid, _ in knn]
            allowed: set[str] = set()
            if ids:
                placeholders = ",".join("?" * len(ids))
                allowed = {
                    r["id"]
                    for r in conn.execute(
                        "SELECT c.id AS id FROM kb_chunks c "
                        "JOIN kb_documents d ON d.id = c.doc_id "
                        f"WHERE c.id IN ({placeholders}){acl_sql}",
                        (*ids, *acl_params),
                    ).fetchall()
                }
            hits: list[tuple[str, float]] = []
            for cid, dist in knn:
                if cid in allowed:
                    hits.append((cid, max(0.0, 1.0 - float(dist))))
                if len(hits) >= limit:
                    break
            return hits
        rows = conn.execute(
            "SELECT c.id AS id, c.embedding AS embedding FROM kb_chunks c "
            "JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE c.embedding IS NOT NULL{acl_sql} "
            "ORDER BY c.created_at DESC, c.id LIMIT ?",
            (*acl_params, _VEC_SCAN_LIMIT),
        ).fetchall()
        scored: list[tuple[str, float]] = []
        for r in rows:
            v = _kvec.unpack_vec(r["embedding"])
            if len(v) == dim:
                scored.append((r["id"], _cosine(qvec, v)))
        scored.sort(key=lambda x: (-x[1], x[0]))
        return scored[:limit]
    finally:
        conn.close()


# ── 队列 ──


def enqueue_job(
    kind: str,
    doc_id: "str | None" = None,
    payload: "dict[str, Any] | None" = None,
    priority: int = 5,
) -> str:
    """投递知识库后台任务（嵌入 / 抽取 / 重建索引…），返回 job id。"""
    jid = f"kj-{_new_id()}"
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO kb_jobs (id, kind, doc_id, payload, priority, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                jid, kind, doc_id,
                json.dumps(payload or {}, ensure_ascii=False),
                priority, _now(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return jid


def next_jobs(limit: int = 20) -> "list[dict[str, Any]]":
    """取可执行任务：pending、未超重试上限、且已过退避时间（next_run_at 空或已到期）。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM kb_jobs WHERE status = 'pending' "
            "AND attempts < max_attempts "
            "AND (next_run_at IS NULL OR next_run_at <= datetime('now')) "
            "ORDER BY priority, created_at, id LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def finish_job(job_id: str) -> bool:
    conn = _conn()
    try:
        cur = conn.execute(
            "UPDATE kb_jobs SET status = 'done', finished_at = ?, next_run_at = NULL "
            "WHERE id = ?",
            (_now(), job_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def fail_job(job_id: str, error: str) -> None:
    """失败一次：attempts+1，指数退避 next_run_at = now + 30s * 2**attempts；
    attempts 达到 max_attempts 时转 failed（不再被 next_jobs 取到）。

    退避基数取**自增后**的 attempts：第一次失败等 60s、第二次 120s、第三次 240s。
    """
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT attempts, max_attempts FROM kb_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return
        attempts = int(row["attempts"]) + 1
        if attempts >= int(row["max_attempts"]):
            conn.execute(
                "UPDATE kb_jobs SET attempts = ?, status = 'failed', last_error = ?, "
                "next_run_at = NULL, finished_at = ? WHERE id = ?",
                (attempts, error[:500], _now(), job_id),
            )
        else:
            delay = 30 * (2 ** attempts)
            conn.execute(
                "UPDATE kb_jobs SET attempts = ?, status = 'pending', last_error = ?, "
                "next_run_at = datetime('now', ?) WHERE id = ?",
                (attempts, error[:500], f"+{delay} seconds", job_id),
            )
        conn.commit()
    finally:
        conn.close()


def retry_job(job_id: str) -> bool:
    """仅 failed 可重试（重置 attempts / 退避时间）；其他状态返回 False。"""
    conn = _conn()
    try:
        cur = conn.execute(
            "UPDATE kb_jobs SET status = 'pending', attempts = 0, next_run_at = NULL, "
            "finished_at = NULL WHERE id = ? AND status = 'failed'",
            (job_id,),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_jobs(status: "str | None" = None, limit: int = 50) -> "list[dict[str, Any]]":
    conn = _conn()
    try:
        if status:
            rows = conn.execute(
                "SELECT * FROM kb_jobs WHERE status = ? ORDER BY created_at DESC, id LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM kb_jobs ORDER BY created_at DESC, id LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ── 审计 ──


def write_audit(
    entity_type: str,
    entity_id: str,
    action: str,
    actor: str = "user",
    old_value: "str | None" = None,
    new_value: "str | None" = None,
    reason: str = "",
) -> None:
    """写 kb_audit 一行（图谱合并 / 角色改写 / 文档删除等可回溯动作都走这里）。"""
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO kb_audit (entity_type, entity_id, action, actor, old_value, "
            "new_value, reason, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                entity_type, entity_id, action, actor, old_value, new_value,
                reason[:300], _now(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


# ── 统计 ──


def stats() -> "dict[str, Any]":
    """知识库总览计数：文档 / 切片 / 实体 / 关系 / 队列 + 已向量化切片数。"""
    conn = _conn()
    try:
        out: dict[str, Any] = {
            "documents": {},
            "chunks": {},
            "entities": {},
            "relations": {},
            "jobs": {},
            "has_embedding": 0,
        }
        for r in conn.execute("SELECT status, COUNT(*) n FROM kb_documents GROUP BY status"):
            out["documents"][r["status"]] = r["n"]
        for r in conn.execute(
            "SELECT COUNT(*) total, "
            "SUM(CASE WHEN extracted_at IS NOT NULL THEN 1 ELSE 0 END) extracted, "
            "SUM(CASE WHEN embedding IS NOT NULL THEN 1 ELSE 0 END) embedded "
            "FROM kb_chunks"
        ):
            out["chunks"] = {
                "total": int(r["total"] or 0),
                "extracted": int(r["extracted"] or 0),
            }
            out["has_embedding"] = int(r["embedded"] or 0)
        for r in conn.execute("SELECT status, COUNT(*) n FROM kb_entities GROUP BY status"):
            out["entities"][r["status"]] = r["n"]
        for r in conn.execute("SELECT status, COUNT(*) n FROM kb_relations GROUP BY status"):
            out["relations"][r["status"]] = r["n"]
        for r in conn.execute("SELECT status, COUNT(*) n FROM kb_jobs GROUP BY status"):
            out["jobs"][r["status"]] = r["n"]
        return out
    finally:
        conn.close()
