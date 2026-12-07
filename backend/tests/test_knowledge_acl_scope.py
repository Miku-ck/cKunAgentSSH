"""知识库 ACL：可见性裁剪必须在 SQL 层做，且 scope=none 是显式禁用而非「没配置」。

守三件事：
1. 片段语义 —— global / role 白名单 / private / status!=ready 的放行边界；
2. 参数化 —— role_id 只出现在参数元组里，绝不进 SQL 字符串（注入面）；
3. fail-closed —— scope='none'（以及未知取值、角色不存在、读库失败）一律不可见。

真库用例的 DDL 单一来源是 `db/knowledge_schema.py`（本文件不抄一份建表 SQL）。
"""
import logging

import pytest

import database as db
from knowledge.acl import load_role_scope, visible_docs_clause

EVIL_ROLE_ID = "'; DROP TABLE kb_documents; --"

DOC_GLOBAL = "d-global"
DOC_ROLE_A = "d-role-a"
DOC_ROLE_B = "d-role-b"
DOC_PRIVATE = "d-private"
DOC_PENDING = "d-pending"

ROLE_A = "role-a"
ROLE_B = "role-b"
ROLE_NONE = "role-none"
ROLE_DIRTY = "role-dirty"


# ── 纯片段（零 IO）──


def test_none_scope_is_constant_false():
    """scope='none' → 片段恒为 FALSE，一个文档都不放行（最关键的一条）。"""
    clause, params = visible_docs_clause(ROLE_A, scope="none")
    assert clause == "(1 = 0)"
    assert params == ()
    # 恒假命题里不该出现任何表名/列名：调用方 AND 进 WHERE 时不会误伤别的条件
    assert "kb_documents" not in clause
    assert "kb_role_docs" not in clause


def test_none_scope_ignores_role_id_entirely():
    clause, params = visible_docs_clause(EVIL_ROLE_ID, scope="none")
    assert EVIL_ROLE_ID not in clause
    assert params == ()


def test_no_role_id_only_allows_global():
    """不给 role 就不能看白名单文档；private 也不放行。"""
    clause, params = visible_docs_clause(None, scope="all")
    assert params == ("global", "ready")
    assert "kb_role_docs" not in clause
    assert clause.count("?") == len(params)


@pytest.mark.parametrize("scope", ["all", "whitelist"])
def test_readable_scopes_allow_global_plus_own_whitelist(scope):
    clause, params = visible_docs_clause(ROLE_A, scope=scope)
    assert params == ("global", "role", ROLE_A, "ready")
    assert "kb_role_docs" in clause
    assert clause.count("?") == len(params)


@pytest.mark.parametrize(
    "role_id,scope",
    [(None, "all"), (ROLE_A, "all"), (ROLE_A, "whitelist"), (ROLE_A, "none")],
)
def test_clause_is_and_joinable_with_matching_placeholders(role_id, scope):
    """片段形如 `(...) AND (...)`，可直接 AND 进 WHERE；`?` 个数 == 参数个数。"""
    clause, params = visible_docs_clause(role_id, scope=scope)
    assert clause.startswith("(")
    assert clause.count("?") == len(params)


def test_role_id_never_reaches_sql_string():
    """恶意 role_id 只能落在参数元组里，SQL 字符串里一个字节都不许有。"""
    clause, params = visible_docs_clause(EVIL_ROLE_ID, scope="all")
    assert EVIL_ROLE_ID not in clause
    assert "DROP" not in clause
    assert EVIL_ROLE_ID in params


def test_unknown_scope_fails_closed(caplog):
    """未知 scope 不是「没配置」，按 none 处理并留日志。"""
    with caplog.at_level(logging.WARNING, logger="knowledge.acl"):
        clause, params = visible_docs_clause(ROLE_A, scope="everything")
    assert clause == "(1 = 0)"
    assert params == ()
    assert any("knowledge_scope" in r.getMessage() for r in caplog.records)


def test_table_alias_must_be_bare_identifier():
    """table_alias 是唯一被拼进 SQL 的外部入参，必须过裸标识符守卫。"""
    clause, _ = visible_docs_clause(ROLE_A, "all", table_alias="c")
    assert "c.visibility" in clause
    with pytest.raises(RuntimeError):
        visible_docs_clause(ROLE_A, "all", table_alias="d; DROP TABLE kb_documents")


# ── 真库验证 ──


@pytest.fixture
def kb_conn(base_db):
    """真库 + kb_* 表 + 种子数据（global/role×2/private/pending 各一篇）。"""
    from db.knowledge_schema import init_knowledge_schema

    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        for doc_id, visibility, status in (
            (DOC_GLOBAL, "global", "ready"),
            (DOC_ROLE_A, "role", "ready"),
            (DOC_ROLE_B, "role", "ready"),
            (DOC_PRIVATE, "private", "ready"),
            (DOC_PENDING, "global", "pending"),
        ):
            conn.execute(
                "INSERT INTO kb_documents (id, title, source_type, visibility, status) "
                "VALUES (?,?,?,?,?)",
                (doc_id, doc_id, "manual", visibility, status),
            )
        for role_id, scope in (
            (ROLE_A, "all"),
            (ROLE_B, "whitelist"),
            (ROLE_NONE, "none"),
            (ROLE_DIRTY, "everything"),
        ):
            conn.execute(
                "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES (?,?,?)",
                (role_id, role_id, scope),
            )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES (?,?)", (ROLE_A, DOC_ROLE_A)
        )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES (?,?)", (ROLE_B, DOC_ROLE_B)
        )
        conn.commit()
        yield conn
    finally:
        conn.close()


def _visible_ids(conn, role_id, scope, alias="d"):
    clause, params = visible_docs_clause(role_id, scope, table_alias=alias)
    rows = conn.execute(
        f"SELECT {alias}.id FROM kb_documents {alias} WHERE 1=1 AND {clause} "
        f"ORDER BY {alias}.id",
        params,
    ).fetchall()
    return [r[0] for r in rows]


def test_real_db_visibility_matrix(kb_conn):
    """白名单不串：role-a 看不到 role-b 的文档；private 与非 ready 谁都看不到。"""
    assert _visible_ids(kb_conn, None, "all") == [DOC_GLOBAL]
    assert _visible_ids(kb_conn, ROLE_A, load_role_scope(ROLE_A)) == [DOC_GLOBAL, DOC_ROLE_A]
    assert _visible_ids(kb_conn, ROLE_B, load_role_scope(ROLE_B)) == [DOC_GLOBAL, DOC_ROLE_B]
    # scope=none：显式禁用，恒空 —— 不能被 `or` 回落成 all
    assert _visible_ids(kb_conn, ROLE_NONE, load_role_scope(ROLE_NONE)) == []
    assert _visible_ids(kb_conn, ROLE_DIRTY, load_role_scope(ROLE_DIRTY)) == []


def test_real_db_only_ready_documents_pass(kb_conn):
    assert DOC_PENDING not in _visible_ids(kb_conn, None, "all")
    kb_conn.execute("UPDATE kb_documents SET status='ready' WHERE id=?", (DOC_PENDING,))
    kb_conn.commit()
    assert DOC_PENDING in _visible_ids(kb_conn, None, "all")


def test_real_db_evil_role_id_is_inert(kb_conn):
    """恶意 role_id 走真库也只当普通参数：查得到 global，表还在。"""
    before = kb_conn.execute("SELECT COUNT(*) FROM kb_documents").fetchone()[0]
    assert _visible_ids(kb_conn, EVIL_ROLE_ID, "all") == [DOC_GLOBAL]
    after = kb_conn.execute("SELECT COUNT(*) FROM kb_documents").fetchone()[0]
    assert after == before


def test_real_db_clause_works_in_join_with_chunks(kb_conn):
    """table_alias 让调用方能拼 `FROM kb_documents d JOIN kb_chunks c ON ...`。"""
    for doc_id in (DOC_GLOBAL, DOC_ROLE_A, DOC_PRIVATE):
        kb_conn.execute(
            "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?,?,?)",
            (f"c-{doc_id}", doc_id, 0, "正文"),
        )
    kb_conn.commit()
    clause, params = visible_docs_clause(ROLE_A, "all", table_alias="d")
    rows = kb_conn.execute(
        "SELECT c.id FROM kb_documents d JOIN kb_chunks c ON c.doc_id = d.id "
        f"WHERE 1=1 AND {clause} ORDER BY c.id",
        params,
    ).fetchall()
    assert [r[0] for r in rows] == [f"c-{DOC_GLOBAL}", f"c-{DOC_ROLE_A}"]


# ── load_role_scope（带 IO）──


def test_load_role_scope_reads_db(kb_conn):
    assert load_role_scope(ROLE_A) == "all"
    assert load_role_scope(ROLE_B) == "whitelist"
    assert load_role_scope(ROLE_NONE) == "none"


def test_load_role_scope_fails_closed(kb_conn):
    """角色不存在 / 空 / 取值非法 → 一律 'none'，绝不回落成 'all'。"""
    assert load_role_scope("no-such-role") == "none"
    assert load_role_scope("") == "none"
    assert load_role_scope("   ") == "none"
    assert load_role_scope(ROLE_DIRTY) == "none"


# ── 检索层：ACL 必须在 SQL 层生效（Phase 4 的真实消费路径）──


@pytest.fixture
def kb_search_db(base_db):
    """真库 + 三篇文档各一条切片（global / role-a / role-b / private）。"""
    from knowledge import store

    store.reset_flags()
    yield base_db
    store.reset_flags()


def _seed_docs() -> "dict[str, str]":
    """返回 {逻辑文档名: chunk_id}，每篇一条命中「nginx」关键词的切片。"""
    import database as db
    from knowledge import store

    conn = db._get_conn()
    try:
        for doc_id, visibility in (
            (DOC_GLOBAL, "global"),
            (DOC_ROLE_A, "role"),
            (DOC_ROLE_B, "role"),
            (DOC_PRIVATE, "private"),
        ):
            conn.execute(
                "INSERT INTO kb_documents (id, title, source_type, visibility, status) "
                "VALUES (?,?,?,?,?)",
                (doc_id, doc_id, "manual", visibility, "ready"),
            )
        for role_id, scope in ((ROLE_A, "all"), (ROLE_B, "whitelist"), (ROLE_NONE, "none")):
            conn.execute(
                "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES (?,?,?)",
                (role_id, role_id, scope),
            )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES (?,?)", (ROLE_A, DOC_ROLE_A)
        )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES (?,?)", (ROLE_B, DOC_ROLE_B)
        )
        conn.commit()
    finally:
        conn.close()

    out: "dict[str, str]" = {}
    for doc_id in (DOC_GLOBAL, DOC_ROLE_A, DOC_ROLE_B, DOC_PRIVATE):
        (cid,) = store.replace_chunks(
            doc_id, [{"ord": 0, "heading": "", "content": "重启 nginx 服务"}]
        )
        out[doc_id] = cid
    return out


@pytest.mark.asyncio
async def test_retrieve_respects_role_whitelist(kb_search_db):
    """检索层不串：role-a 检索不到 role-b 的切片，private 对谁都不出现。"""
    from knowledge import retrieve

    seed = _seed_docs()
    by_doc = {cid: name for name, cid in seed.items()}

    a_hits = await retrieve.search("nginx", role_id=ROLE_A)
    assert {by_doc[h.chunk_id] for h in a_hits} == {DOC_GLOBAL, DOC_ROLE_A}

    b_hits = await retrieve.search("nginx", role_id=ROLE_B)
    assert {by_doc[h.chunk_id] for h in b_hits} == {DOC_GLOBAL, DOC_ROLE_B}


@pytest.mark.asyncio
async def test_retrieve_scope_none_reads_nothing(kb_search_db):
    """scope='none' 是显式禁用：检索结果恒空，不得回落成 'all'。"""
    from knowledge import retrieve

    _seed_docs()
    assert await retrieve.search("nginx", role_id=ROLE_NONE) == []
    assert await retrieve.retrieve_for_injection("nginx", role_id=ROLE_NONE) == []


@pytest.mark.asyncio
async def test_retrieve_without_role_only_sees_global(kb_search_db):
    from knowledge import retrieve

    seed = _seed_docs()
    by_doc = {cid: name for name, cid in seed.items()}
    hits = await retrieve.search("nginx")
    assert {by_doc[h.chunk_id] for h in hits} == {DOC_GLOBAL}


@pytest.mark.asyncio
async def test_private_document_never_retrievable(kb_search_db):
    """private 文档对任何角色（含不给角色）都不可见。"""
    from knowledge import retrieve

    seed = _seed_docs()
    private_chunk = seed[DOC_PRIVATE]
    for role_id in ("", ROLE_A, ROLE_B, ROLE_NONE):
        hits = await retrieve.search("nginx", role_id=role_id)
        assert private_chunk not in {h.chunk_id for h in hits}
