"""AI 知识库 + 知识图谱 —— Phase 1 存储层建表（kb_* 全域）。

调用点：database.init_db 在 experts/plugins 段之后、`PRAGMA user_version` 之前。
刻意放在版本守卫**之外**：结构版本命中时 init_db 会整段跳过 executescript，
把新表留在脚本里会让升级上来的旧库（以及自建精简库的测试）永远没有 kb_* 表。

幂等：全部 `CREATE TABLE/INDEX IF NOT EXISTS`，重复 init_db 不报错。
kb 表**不进** `_SCHEMA_CORE_TABLES`：核心表是版本短路的判据，知识库缺表不该
让全量 DDL 重跑（重跑成本 ~110ms），本函数每次启动都会补齐。

与 `memories` 表零关系：mstore 的 trim_pools / decay_memories / retire_all_unpinned
三条 SQL 都不带 scope 条件（见 mstore.py 注释），知识库写进去会被周期性淘汰误删。
"""
import logging
import sqlite3

logger = logging.getLogger(__name__)

FTS_FLAG_KEY = "knowledge.fts"

# (表名, 建表 SQL) —— 表名与字段名是跨阶段契约（Phase 2 抽取 / Phase 4 ACL 都按
# 这些列名写 SQL），改名等于改契约，不要"顺手规范化"。
_TABLES: tuple[tuple[str, str], ...] = (
    (
        "kb_documents",
        """
        CREATE TABLE IF NOT EXISTS kb_documents (
            id              TEXT PRIMARY KEY,
            title           TEXT DEFAULT '',
            source_type     TEXT NOT NULL,
            source_ref      TEXT DEFAULT '',
            mime            TEXT DEFAULT 'text/plain',
            lang            TEXT DEFAULT 'zh',
            byte_size       INTEGER DEFAULT 0,
            content_hash    TEXT DEFAULT '',
            content         TEXT DEFAULT '',
            chunk_count     INTEGER DEFAULT 0,
            status          TEXT DEFAULT 'pending',
            error           TEXT DEFAULT '',
            visibility      TEXT DEFAULT 'global',
            author_role_id  TEXT,
            created_by      TEXT DEFAULT 'user',
            summary         TEXT DEFAULT '',
            created_at      TEXT DEFAULT (datetime('now')),
            updated_at      TEXT DEFAULT (datetime('now'))
        )
        """,
    ),
    (
        "kb_chunks",
        """
        CREATE TABLE IF NOT EXISTS kb_chunks (
            id               TEXT PRIMARY KEY,
            doc_id           TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
            ord              INTEGER NOT NULL,
            heading          TEXT DEFAULT '',
            content          TEXT NOT NULL,
            char_start       INTEGER DEFAULT 0,
            char_end         INTEGER DEFAULT 0,
            token_est        INTEGER DEFAULT 0,
            embedding        BLOB,
            embedding_src    TEXT DEFAULT '',
            speaker_role_id  TEXT,
            extracted_at     TEXT,
            hit_count        INTEGER DEFAULT 0,
            last_hit_at      TEXT,
            created_at       TEXT DEFAULT (datetime('now'))
        )
        """,
    ),
    (
        "kb_entities",
        """
        CREATE TABLE IF NOT EXISTS kb_entities (
            id             TEXT PRIMARY KEY,
            name           TEXT NOT NULL,
            norm_key       TEXT NOT NULL UNIQUE,
            type           TEXT DEFAULT 'concept',
            aliases        TEXT DEFAULT '[]',
            description    TEXT DEFAULT '',
            mention_count  INTEGER DEFAULT 0,
            confidence     REAL DEFAULT 0.5,
            status         TEXT DEFAULT 'active',
            merged_into    TEXT,
            created_at     TEXT DEFAULT (datetime('now')),
            updated_at     TEXT DEFAULT (datetime('now'))
        )
        """,
    ),
    (
        "kb_relations",
        """
        CREATE TABLE IF NOT EXISTS kb_relations (
            id              TEXT PRIMARY KEY,
            src_id          TEXT NOT NULL REFERENCES kb_entities(id) ON DELETE CASCADE,
            dst_id          TEXT NOT NULL REFERENCES kb_entities(id) ON DELETE CASCADE,
            rel_type        TEXT NOT NULL,
            weight          REAL DEFAULT 0.0,
            confidence      REAL DEFAULT 0.5,
            evidence_count  INTEGER DEFAULT 0,
            status          TEXT DEFAULT 'active',
            created_at      TEXT DEFAULT (datetime('now')),
            updated_at      TEXT DEFAULT (datetime('now')),
            UNIQUE(src_id, dst_id, rel_type)
        )
        """,
    ),
    (
        "kb_mentions",
        """
        CREATE TABLE IF NOT EXISTS kb_mentions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id   TEXT NOT NULL REFERENCES kb_entities(id) ON DELETE CASCADE,
            chunk_id    TEXT NOT NULL REFERENCES kb_chunks(id) ON DELETE CASCADE,
            doc_id      TEXT NOT NULL,
            surface     TEXT NOT NULL,
            offset      INTEGER DEFAULT 0,
            weight      REAL DEFAULT 1.0,
            UNIQUE(entity_id, chunk_id, surface)
        )
        """,
    ),
    (
        "kb_relation_evidence",
        """
        CREATE TABLE IF NOT EXISTS kb_relation_evidence (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            relation_id  TEXT NOT NULL REFERENCES kb_relations(id) ON DELETE CASCADE,
            chunk_id     TEXT NOT NULL REFERENCES kb_chunks(id) ON DELETE CASCADE,
            snippet      TEXT DEFAULT '',
            confidence   REAL DEFAULT 0.5,
            UNIQUE(relation_id, chunk_id)
        )
        """,
    ),
    (
        "kb_roles",
        """
        CREATE TABLE IF NOT EXISTS kb_roles (
            id                 TEXT PRIMARY KEY,
            name               TEXT NOT NULL,
            identity           TEXT DEFAULT '',
            tone               TEXT DEFAULT '',
            values_text        TEXT DEFAULT '',
            style              TEXT DEFAULT '',
            knowledge_scope    TEXT DEFAULT 'all',
            source_persona_id  TEXT,
            is_builtin         INTEGER DEFAULT 0,
            enabled            INTEGER DEFAULT 1,
            created_at         TEXT DEFAULT (datetime('now')),
            updated_at         TEXT DEFAULT (datetime('now'))
        )
        """,
    ),
    (
        "kb_role_docs",
        """
        CREATE TABLE IF NOT EXISTS kb_role_docs (
            role_id  TEXT NOT NULL REFERENCES kb_roles(id) ON DELETE CASCADE,
            doc_id   TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
            PRIMARY KEY(role_id, doc_id)
        )
        """,
    ),
    (
        "kb_entity_perspectives",
        """
        CREATE TABLE IF NOT EXISTS kb_entity_perspectives (
            entity_id  TEXT NOT NULL REFERENCES kb_entities(id) ON DELETE CASCADE,
            role_id    TEXT NOT NULL REFERENCES kb_roles(id) ON DELETE CASCADE,
            stance     TEXT DEFAULT '',
            weight     REAL DEFAULT 1.0,
            PRIMARY KEY(entity_id, role_id)
        )
        """,
    ),
    (
        "kb_user_profile",
        """
        CREATE TABLE IF NOT EXISTS kb_user_profile (
            id              TEXT PRIMARY KEY,
            kind            TEXT NOT NULL,
            key             TEXT NOT NULL UNIQUE,
            value           TEXT DEFAULT '',
            score           REAL DEFAULT 0.5,
            evidence_count  INTEGER DEFAULT 0,
            pinned          INTEGER DEFAULT 0,
            first_seen      TEXT DEFAULT (datetime('now')),
            last_seen       TEXT DEFAULT (datetime('now')),
            updated_at      TEXT DEFAULT (datetime('now'))
        )
        """,
    ),
    (
        "kb_jobs",
        """
        CREATE TABLE IF NOT EXISTS kb_jobs (
            id            TEXT PRIMARY KEY,
            kind          TEXT NOT NULL,
            doc_id        TEXT,
            payload       TEXT DEFAULT '{}',
            priority      INTEGER DEFAULT 5,
            status        TEXT DEFAULT 'pending',
            attempts      INTEGER DEFAULT 0,
            max_attempts  INTEGER DEFAULT 3,
            last_error    TEXT DEFAULT '',
            next_run_at   TEXT,
            created_at    TEXT DEFAULT (datetime('now')),
            started_at    TEXT,
            finished_at   TEXT
        )
        """,
    ),
    (
        "kb_audit",
        """
        CREATE TABLE IF NOT EXISTS kb_audit (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type  TEXT NOT NULL,
            entity_id    TEXT NOT NULL,
            action       TEXT NOT NULL,
            actor        TEXT DEFAULT 'user',
            old_value    TEXT,
            new_value    TEXT,
            reason       TEXT DEFAULT '',
            created_at   TEXT DEFAULT (datetime('now'))
        )
        """,
    ),
    # ── 组织结构（文件夹 / 画布）──
    # 这三张表是「知识库怎么摆」而不是「知识库里有什么」：不进切片、不进向量、
    # 不进检索。刻意不建外键 —— 文档被删后归属行会变孤儿，由 db/knowledge_org.py
    # 的 prune_orphan_doc_links 显式清；级联删除会把「用户摆好的结构」静默带走。
    (
        "kb_folders",
        """
        CREATE TABLE IF NOT EXISTS kb_folders (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            open        INTEGER NOT NULL DEFAULT 1,
            sort_order  INTEGER NOT NULL DEFAULT 0,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        )
        """,
    ),
    (
        "kb_doc_folders",
        """
        CREATE TABLE IF NOT EXISTS kb_doc_folders (
            doc_id     TEXT PRIMARY KEY,
            folder_id  TEXT NOT NULL
        )
        """,
    ),
    (
        "kb_canvases",
        """
        CREATE TABLE IF NOT EXISTS kb_canvases (
            id          TEXT PRIMARY KEY,
            title       TEXT NOT NULL DEFAULT '',
            folder_id   TEXT,
            nodes_json  TEXT NOT NULL DEFAULT '[]',
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        )
        """,
    ),
)

# (索引名, 建索引 SQL)
_INDEXES: tuple[tuple[str, str], ...] = (
    ("ix_kb_documents_status", "CREATE INDEX IF NOT EXISTS ix_kb_documents_status ON kb_documents(status, updated_at DESC)"),
    ("ix_kb_documents_hash", "CREATE INDEX IF NOT EXISTS ix_kb_documents_hash ON kb_documents(content_hash)"),
    ("ix_kb_documents_acl", "CREATE INDEX IF NOT EXISTS ix_kb_documents_acl ON kb_documents(visibility, author_role_id)"),
    ("ix_kb_chunks_doc_ord", "CREATE INDEX IF NOT EXISTS ix_kb_chunks_doc_ord ON kb_chunks(doc_id, ord)"),
    ("ix_kb_chunks_extracted", "CREATE INDEX IF NOT EXISTS ix_kb_chunks_extracted ON kb_chunks(extracted_at)"),
    ("ix_kb_entities_type_status", "CREATE INDEX IF NOT EXISTS ix_kb_entities_type_status ON kb_entities(type, status)"),
    ("ix_kb_entities_mention", "CREATE INDEX IF NOT EXISTS ix_kb_entities_mention ON kb_entities(mention_count DESC)"),
    ("ix_kb_relations_src", "CREATE INDEX IF NOT EXISTS ix_kb_relations_src ON kb_relations(src_id, status)"),
    ("ix_kb_relations_dst", "CREATE INDEX IF NOT EXISTS ix_kb_relations_dst ON kb_relations(dst_id, status)"),
    ("ix_kb_mentions_chunk", "CREATE INDEX IF NOT EXISTS ix_kb_mentions_chunk ON kb_mentions(chunk_id)"),
    ("ix_kb_mentions_entity", "CREATE INDEX IF NOT EXISTS ix_kb_mentions_entity ON kb_mentions(entity_id)"),
    # 文档视角的图谱查询按 doc_id 聚合 / 过滤（doc_graph 的共现 JOIN、doc_entities 的
    # 「这篇文档提到哪些实体」），没有这个索引只能全表扫 kb_mentions。
    ("ix_kb_mentions_doc", "CREATE INDEX IF NOT EXISTS ix_kb_mentions_doc ON kb_mentions(doc_id)"),
    ("ix_kb_mentions_entity_doc", "CREATE INDEX IF NOT EXISTS ix_kb_mentions_entity_doc ON kb_mentions(entity_id, doc_id)"),
    ("ix_kb_relation_evidence_rel", "CREATE INDEX IF NOT EXISTS ix_kb_relation_evidence_rel ON kb_relation_evidence(relation_id)"),
    ("ix_kb_user_profile_kind", "CREATE INDEX IF NOT EXISTS ix_kb_user_profile_kind ON kb_user_profile(kind, score DESC)"),
    ("ix_kb_jobs_queue", "CREATE INDEX IF NOT EXISTS ix_kb_jobs_queue ON kb_jobs(status, priority, next_run_at)"),
    ("ix_kb_jobs_doc", "CREATE INDEX IF NOT EXISTS ix_kb_jobs_doc ON kb_jobs(doc_id)"),
    ("ix_kb_audit_entity", "CREATE INDEX IF NOT EXISTS ix_kb_audit_entity ON kb_audit(entity_type, entity_id, id DESC)"),
    ("ix_kb_folders_sort", "CREATE INDEX IF NOT EXISTS ix_kb_folders_sort ON kb_folders(sort_order, created_at)"),
    ("ix_kb_doc_folders_folder", "CREATE INDEX IF NOT EXISTS ix_kb_doc_folders_folder ON kb_doc_folders(folder_id)"),
    ("ix_kb_canvases_folder", "CREATE INDEX IF NOT EXISTS ix_kb_canvases_folder ON kb_canvases(folder_id, updated_at DESC)"),
)


def kb_table_names() -> tuple[str, ...]:
    """本模块负责的全部表名（测试守卫用：init_db 之后必须张张都在）。"""
    return tuple(name for name, _ in _TABLES)


def kb_index_names() -> tuple[str, ...]:
    return tuple(name for name, _ in _INDEXES)


def _set_flag(conn, key: str, value: str) -> None:
    """写 app_settings 标记。

    app_settings 缺失只可能发生在「有人绕过 init_db 单独调本函数」时，
    那时知识库整片不可用；这里降级记日志，不让 init_db 崩。
    """
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value) VALUES(?, ?)",
            (key, value),
        )
    except sqlite3.Error as e:
        logger.warning("写知识库标记 %s=%s 失败: %s", key, value, e)


def init_knowledge_schema(conn) -> None:
    """建齐 kb_* 表与索引（幂等）。事务由调用方持有（init_db 末尾统一 commit）。"""
    for name, ddl in _TABLES:
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError as e:
            # 形状不符（同名旧表缺列）不该让整个 init_db 崩：知识库是增量能力，
            # 缺表只让 kb 侧调用方各自降级，不影响会话 / Agent / cKunBot。
            logger.error("知识库表 %s 建表失败: %s", name, e)
            continue
    # 旧库补列：CREATE TABLE IF NOT EXISTS 不会给已存在的表加新列，
    # kb_documents.summary（写作页头部的文档摘要）是后加的，升级上来的库必须 ALTER，
    # 否则详情 SELECT * 取到 NULL、保存报 no such column。幂等：列在则跳过。
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(kb_documents)")}
        if cols and "summary" not in cols:
            conn.execute("ALTER TABLE kb_documents ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
    except sqlite3.Error as e:
        logger.error("kb_documents 补 summary 列失败: %s", e)

    for name, ddl in _INDEXES:
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError as e:
            logger.error("知识库索引 %s 建索引失败: %s", name, e)

    # FTS5 侧表：内容由写入侧用 text.tokenize 重分词后写入，故侧表只存 cid + tok
    # （与 memory_fts 同范式）。不支持 FTS5 的旧 SQLite 走 except，
    # knowledge.fts='0' 让 store.fts_hits 退回词重叠。
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS kb_chunk_fts USING fts5(cid UNINDEXED, tok)"
        )
        _set_flag(conn, FTS_FLAG_KEY, "1")
    except sqlite3.OperationalError as e:
        logger.warning("FTS5 不可用，知识库关键词检索退回词重叠: %s", e)
        _set_flag(conn, FTS_FLAG_KEY, "0")
