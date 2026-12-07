"""知识库可见性裁剪 —— 纯 SQL 片段构造器（零 IO：不自己开连接、不执行查询）。

分工（调用方按这个顺序用，别把两步揉在一起）：

1. `load_role_scope(role_id)` 查 `kb_roles.knowledge_scope`（本模块唯一带 IO 的入口）；
2. `visible_docs_clause(role_id, scope, table_alias=...)` 拿回 `(SQL 片段, 参数元组)`；
3. 调用方把片段 AND 进自己的 WHERE，参数按片段里 `?` 出现的顺序拼进自己的参数元组
   （片段不自带 `AND` 前缀以外的语法，位置参数个数必须与 `?` 个数一致）。

── 纪律一：过滤必须在 SQL 层做，不能检索完再 Python 后过滤 ──
后过滤会把不可见的高分片先排进 top_k、再删掉：top_k 实际缩水，RRF 的名次是
「被删掉的那些」顶出来的，实际召回退化成随机。可见性是检索条件的一部分，不是
检索之后的清洗。

── 纪律二：knowledge_scope='none' 是显式「不读知识」，绝不能用 `or` 回落成 'all' ──
空/禁用是「禁用」的显式值，不是「没配置」。用 `or` 兜底会把「禁用」悄悄放大成
「读全部」。同款告警见 `agent/tools/builtin/memory_tools.py` 的 `_host_scopes`：
「空列表是『不读记忆』的显式值，不能用 `or` 退回默认 —— 那会把『禁用』悄悄放大成
『读全部』」。本模块同理：scope 取不到、取值非法、角色不存在，一律 fail-closed。

依赖方向：`knowledge/*` 只允许 import `db/*` / `agent.memory.*` / `agent.cost_tracker`，
禁止 `bot.*` / `agent.tools.*` / `routes.*`（见 `knowledge/__init__.py`）。
"""
from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)

SCOPE_ALL = "all"
SCOPE_WHITELIST = "whitelist"
SCOPE_NONE = "none"

VISIBILITY_GLOBAL = "global"
VISIBILITY_ROLE = "role"
STATUS_READY = "ready"

# 只有这两个 scope 允许读知识；其余（含 'none'、脏值、None）一律按不可见处理。
# 注意 'all' 与 'whitelist' 目前同义：都只放行「global + 该角色白名单内的 role 文档」。
# 别把 'all' 理解成「忽略白名单」—— 白名单是跨角色隔离的闸门，scope 管的是「读不读」。
_READABLE_SCOPES = frozenset({SCOPE_ALL, SCOPE_WHITELIST})

# scope=none 时的常量假命题。参数元组为空，调用方的参数顺序不受影响。
_FALSE_CLAUSE = "(1 = 0)"


def visible_docs_clause(
    role_id: str | None,
    scope: str = SCOPE_ALL,
    *,
    table_alias: str = "d",
) -> tuple[str, tuple]:
    """返回 `(SQL 片段, 参数元组)`，片段形如 `(...) AND (...)`，可直接 AND 进 WHERE。

    语义：
    - role_id 为空/None → 只放行 visibility='global'（不给 role 就不能看白名单文档）
    - scope='all' / 'whitelist' → 放行 global + role（仅该角色白名单内的）
    - scope='none'（或任何未知取值）→ 什么都不放行，片段恒为 FALSE
    - visibility='private' 的文档对任何角色都不可见（分支里根本没有它）
    - 只放行 status='ready' 的文档（parsing/failed/archived 都不进检索）

    scope 必须由调用方先解析好（`load_role_scope`）再传进来 —— 本函数零 IO，
    不自己查 `kb_roles`，因此也不能自己判断「这个 role 到底能不能读知识」。
    """
    # table_alias 是唯一被拼进 SQL 的外部入参，必须过裸标识符守卫（db/_conn.py 同一份
    # 判据）：手滑写出空格/引号/分号时当场抛，而不是静默生成语义被改写的 SQL。
    # 局部导入：片段构造是零 IO 热路径，不该在模块导入期把整个 db 包（连带 database）
    # 拉进来（同 AGENTS.md「拆分模块用函数内局部导入引用原模块」的口径）。
    from db._conn import _assert_sql_ident

    _assert_sql_ident(table_alias)
    a = table_alias

    if scope not in _READABLE_SCOPES:
        if scope != SCOPE_NONE:
            logger.warning("未知的 knowledge_scope=%r，按 none（不可见）处理", scope)
        return _FALSE_CLAUSE, ()

    if not role_id:
        return (
            f"({a}.visibility = ? AND {a}.status = ?)",
            (VISIBILITY_GLOBAL, STATUS_READY),
        )

    clause = (
        f"({a}.visibility = ? OR ({a}.visibility = ? AND EXISTS ("
        f"SELECT 1 FROM kb_role_docs rd WHERE rd.doc_id = {a}.id AND rd.role_id = ?"
        f"))) AND ({a}.status = ?)"
    )
    # role_id 只以参数形式出现，绝不拼进 SQL 字符串（注入风险）。
    return clause, (VISIBILITY_GLOBAL, VISIBILITY_ROLE, role_id, STATUS_READY)


def load_role_scope(role_id: str) -> str:
    """查 `kb_roles.knowledge_scope`，返回 'all' / 'whitelist' / 'none'。

    角色不存在、为空、取值非法或读库失败，一律返回 'none'（未知角色 fail-closed）：
    退化成「不读知识」只是少答一点，退化成「读全部」会把别人的白名单内容当成本
    角色的知识喂给模型。

    只看 `knowledge_scope`；角色是否 `enabled` 由角色解析层判定，本函数不越权代判。
    """
    if not role_id or not str(role_id).strip():
        return SCOPE_NONE

    from db._conn import _get_conn

    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT knowledge_scope FROM kb_roles WHERE id = ?", (role_id,)
        ).fetchone()
    except sqlite3.Error as e:
        # 知识库表还没建（增量能力未启用）/ 读库失败：fail-closed 退化成不读知识，
        # 并留日志 —— 静默退化会让「知识库没生效」在用户侧无从排查。
        logger.warning("读取角色 %s 的 knowledge_scope 失败，按 none 处理: %s", role_id, e)
        return SCOPE_NONE
    finally:
        conn.close()

    if row is None:
        return SCOPE_NONE
    scope = str(row[0] or "").strip()
    if scope not in _READABLE_SCOPES:
        if scope and scope != SCOPE_NONE:
            logger.warning("角色 %s 的 knowledge_scope=%r 非法，按 none 处理", role_id, scope)
        return SCOPE_NONE
    return scope
