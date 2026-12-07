"""知识库建表幂等与升级守卫。

钉住三条不变量：
1. 重复 init_db 不报错、kb_* 表与索引一张不少（启动路径每次都跑这段 DDL）。
2. kb_* 建表在**版本守卫之外**：结构版本已命中（init_db 整段跳过 executescript）
   或 user_version 被清零（老库升级）时，kb 表都必须照样补齐。
3. FTS5 可用性标记落在 app_settings，与 kb_chunk_fts 侧表是否真存在同源。
"""
import database as db
from db.knowledge_schema import FTS_FLAG_KEY, kb_index_names, kb_table_names


def _object_names(conn, kind: str) -> set:
    return {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))
    }


def _drop_all_kb_objects(conn) -> None:
    """把 kb_* 整片删掉，模拟「升级上来的旧库 / 外部工具清过库」。"""
    for name in reversed(kb_table_names()):
        conn.execute(f"DROP TABLE IF EXISTS {name}")
    conn.execute("DROP TABLE IF EXISTS kb_chunk_fts")
    conn.commit()


def test_repeated_init_db_keeps_all_kb_tables_and_indexes(base_db):
    """重复 init_db 不报错，且 kb 表 / 索引齐全。"""
    db.init_db(base_db)
    db.init_db(base_db)

    conn = db._get_conn()
    try:
        tables = _object_names(conn, "table")
        indexes = _object_names(conn, "index")
    finally:
        conn.close()

    missing_tables = [t for t in kb_table_names() if t not in tables]
    missing_indexes = [i for i in kb_index_names() if i not in indexes]
    assert missing_tables == [], f"kb 表缺失: {missing_tables}"
    assert missing_indexes == [], f"kb 索引缺失: {missing_indexes}"


def test_kb_tables_created_even_when_schema_version_short_circuits(base_db):
    """结构版本已命中时 init_db 跳过建表脚本，但 kb_* 必须照样补齐。

    这正是「kb 建表放在 experts/plugins 段之后、版本守卫之外」的理由：留在脚本里
    等于升级上来的库永远没有 kb 表。
    """
    conn = db._get_conn()
    try:
        _drop_all_kb_objects(conn)
        conn.execute(f"PRAGMA user_version = {int(db._SCHEMA_VERSION)}")
        conn.commit()
        assert db._schema_is_current(conn) is True
    finally:
        conn.close()

    db.init_db(base_db)

    conn = db._get_conn()
    try:
        tables = _object_names(conn, "table")
    finally:
        conn.close()
    assert [t for t in kb_table_names() if t not in tables] == []


def test_upgrade_from_zero_user_version_creates_kb_tables(base_db):
    """老库（user_version=0，kb 表从未建过）升级后 kb 表必须存在。"""
    conn = db._get_conn()
    try:
        _drop_all_kb_objects(conn)
        conn.execute("PRAGMA user_version = 0")
        conn.commit()
        assert db._schema_is_current(conn) is False
    finally:
        conn.close()

    db.init_db(base_db)

    conn = db._get_conn()
    try:
        tables = _object_names(conn, "table")
    finally:
        conn.close()
    assert [t for t in kb_table_names() if t not in tables] == []


def test_fts_flag_lands_in_app_settings(base_db):
    """knowledge.fts 标记必须落库，且与 kb_chunk_fts 侧表是否真存在同源。"""
    conn = db._get_conn()
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (FTS_FLAG_KEY,)
        ).fetchone()
        assert row is not None, "knowledge.fts 标记没写进 app_settings"
        flag = row[0]
        assert flag in ("0", "1")
        side_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kb_chunk_fts'"
        ).fetchone()
        # 标记为 1 ⇔ 侧表真建起来了；两侧不同源意味着 mstore/检索层会对着空表查
        assert bool(side_table) is (flag == "1")
    finally:
        conn.close()


def test_kb_tables_are_not_schema_core_tables():
    """kb 表不进 _SCHEMA_CORE_TABLES：核心表是版本短路的判据，缺 kb 不该触发全量 DDL。"""
    for name in kb_table_names():
        assert name not in db._SCHEMA_CORE_TABLES
