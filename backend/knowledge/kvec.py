"""知识库向量侧表（kb_chunk_vec）—— 与 agent/memory/vec.py 同形但独立一份。

为什么不复用 `agent/memory/vec.py`（一个字都不改它）：
1. vec.py 硬编码了表名 `memories_vec` 与设置键 `memory_v2.vec_dim`，并且在维度
   漂移时 `DROP TABLE` 重建。把这些参数化/泛化成"通用 vec 层"，等于让知识库换
   embedding 模型时把 Agent 记忆与 cKunBot 记忆两个线上域的向量整表删掉 ——
   一次无害的知识库重建会变成数据事故。
2. vec.py 的 `_VEC_DIM` 是**单值全局**：记忆侧与知识库侧维度互不相同（可能一个用
   1536 维、一个用 768 维），共用一个全局维度缓存必然互相覆盖，DROP 误伤。
3. 因此本模块自持表名、设置键与维度缓存，只从 vec.py 取三个与表无关的纯函数：
   pack_vec / unpack_vec（BLOB 编解码）与 vec_available（按连接探测 sqlite-vec
   扩展是否可用）。

降级口径与 vec.py 一致：扩展不可用 / 建表失败 / KNN 报错 → 调用方走 Python 余弦
全表扫描兜底；降级标记按底层连接缓存（线程本地连接池下逐连接生效），不做进程级
全局，避免误伤其他线程的连接。
"""
import logging

from agent.memory.vec import pack_vec, unpack_vec, vec_available  # noqa: F401  (re-export)

logger = logging.getLogger(__name__)

__all__ = [
    "KB_VEC_TABLE",
    "KB_VEC_DIM_KEY",
    "pack_vec",
    "unpack_vec",
    "vec_available",
    "ensure_vec_table",
    "vec_upsert",
    "vec_delete",
    "vec_knn",
    "reset_probe",
]

KB_VEC_TABLE = "kb_chunk_vec"          # 表名是本模块私有常量，绝不接受外部入参
KB_VEC_DIM_KEY = "knowledge.vec_dim"    # 与 memory_v2.vec_dim 分开存，互不覆盖
_PK = "chunk_id"

_KB_VEC_OK_CONNS: dict = {}             # 底层连接对象 -> 知识侧 vec 表是否可用
_KB_VEC_DIM: "int | None" = None        # 当前 kb_chunk_vec 维度（仅知识侧）


def _raw_conn(conn):
    """剥掉 _PooledConnection 薄壳，取长寿命的底层 sqlite3.Connection。

    包装对象每次 _get_conn() 都新建，按它缓存永远不命中；底层连接按对象身份
    可哈希。与 vec.py 同口径（此处不 import 它的私有 _raw_conn，避免绑死）。
    """
    return getattr(conn, "_conn", conn)


def reset_probe() -> None:
    """测试用：重置知识侧探测缓存（不动 vec.py 的记忆侧缓存）。"""
    global _KB_VEC_DIM
    _KB_VEC_OK_CONNS.clear()
    _KB_VEC_DIM = None


def ensure_vec_table(conn, dim: int) -> bool:
    """建/重建 kb_chunk_vec（维度漂移时重建，**只重建知识侧**）。返回是否可用。"""
    global _KB_VEC_DIM
    raw = _raw_conn(conn)
    if _KB_VEC_OK_CONNS.get(raw) is False:
        return False
    if not vec_available(conn):
        return False
    try:
        if _KB_VEC_DIM is None:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (KB_VEC_DIM_KEY,)
            ).fetchone()
            _KB_VEC_DIM = int(row[0]) if row and row[0] else None
        if _KB_VEC_DIM is not None and _KB_VEC_DIM != dim:
            conn.execute(f"DROP TABLE IF EXISTS {KB_VEC_TABLE}")
            _KB_VEC_DIM = None
        if _KB_VEC_DIM is None:
            conn.execute(f"DROP TABLE IF EXISTS {KB_VEC_TABLE}")
            conn.execute(
                f"CREATE VIRTUAL TABLE {KB_VEC_TABLE} USING vec0("
                f"{_PK} TEXT PRIMARY KEY, "
                f"embedding float[{int(dim)}] distance_metric=cosine)"
            )
            _KB_VEC_DIM = dim
            conn.execute(
                "INSERT OR REPLACE INTO app_settings(key, value) VALUES(?, ?)",
                (KB_VEC_DIM_KEY, str(dim)),
            )
        return True
    except Exception as e:
        logger.debug("知识库 sqlite-vec 表初始化失败，退回 Python 扫描: %s", e)
        # 只标记当前连接（原实现若做成进程级全局会误伤其他线程的连接）
        _KB_VEC_OK_CONNS[raw] = False
        return False


def vec_upsert(conn, chunk_id: str, blob: bytes, dim: int) -> None:
    if not ensure_vec_table(conn, dim):
        return
    try:
        conn.execute(f"DELETE FROM {KB_VEC_TABLE} WHERE {_PK} = ?", (chunk_id,))
        conn.execute(
            f"INSERT INTO {KB_VEC_TABLE}({_PK}, embedding) VALUES(?, ?)",
            (chunk_id, blob),
        )
    except Exception as e:
        logger.debug("知识库 vec upsert 失败（不影响扫描兜底）: %s", e)


def vec_delete(conn, chunk_id: str) -> None:
    try:
        conn.execute(f"DELETE FROM {KB_VEC_TABLE} WHERE {_PK} = ?", (chunk_id,))
    except Exception as e:
        # 表不存在 / 扩展未加载：扫描兜底路径没有"残留行"概念，忽略即正确
        logger.debug("知识库 vec delete 跳过（表不存在或扩展未加载）: %s", e)


def vec_knn(conn, qblob: bytes, k: int) -> "list[tuple[str, float]] | None":
    """返回 [(chunk_id, cosine_distance)]；不可用返回 None（调用方走扫描兜底）。"""
    if not vec_available(conn):
        return None
    try:
        rows = conn.execute(
            f"SELECT {_PK} AS cid, distance FROM {KB_VEC_TABLE} "
            "WHERE embedding MATCH ? AND k = ?",
            (qblob, k),
        ).fetchall()
        return [(r["cid"], r["distance"]) for r in rows]
    except Exception as e:
        logger.debug("知识库 vec KNN 失败，退回扫描: %s", e)
        return None
