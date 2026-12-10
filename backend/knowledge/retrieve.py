"""知识库检索融合层 —— FTS / 向量 / 图扩展三路召回 → RRF 融合 → 断层截尾 → 预算裁剪。

与 `agent/memory/retriever.py` 的关系：**另建，不泛化**。retriever 的 `Hit` 字段
（kind / scope / status / importance）是 memories 专用，而 `bot/memory.py` 的 `recall()`
直接吃它并做 `_rerank` —— 改 `Hit` 字段等于一次动两个域的契约。可共享的只有 RRF 公式
（k=60）、余弦下限 0.3、相对断层 0.15 与 `estimate_tokens`，故复制一份，由
`tests/test_knowledge_retrieve_rrf.py` 钉住。

与 memories 的边界（两边都不许越界）：
- 表不同：`kb_chunks` / `kb_chunk_fts` / `kb_chunk_vec` vs `memories` / `memory_fts` /
  `memories_vec`。记忆检索不查知识表，知识检索不查 memories。
- 知识**永不衰减**，只有用户显式归档 / 删除（mstore 的 trim_pools / decay_memories /
  retire_all_unpinned 三条 SQL 都不带 scope 条件，知识写进 memories 会被周期性淘汰误删）。
- 注入段是独立的 `[知识]`，与 `[mem:...]` 那条记忆注入段并列，预算两本账。
- 可见性走 `kb_documents.visibility` + `kb_role_docs`，不是 memories 的 `scope`。

证据溯源是知识库相对 memories 的核心增量：`KHit` 带 `via`（哪一路召回）与
`doc_id / heading / char_start / char_end`（原文偏移可还原），memories 只有一个
`source` 字符串，做不到。

依赖方向：`knowledge/*` → `agent.memory.{vec,text}` + `agent.cost_tracker` + `db/*`；
禁止 `bot.*` / `agent.tools.*` / `routes.*`。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from agent.cost_tracker import estimate_tokens
from agent.memory.text import tokenize

from . import acl as _acl
from . import kvec as _kvec
from . import store
from .graph_store import norm_key

logger = logging.getLogger(__name__)

# ── 融合口径（与 retriever.py 同值，复制而非共享，见模块 docstring）──
_RRF_K = 60
_RECALL_LIMIT = 20
MIN_COSINE = 0.3
GAP_RATIO = 0.15

# ── 图扩展参数 ──
SEED_MAX = 8            # 种子实体上限
MAX_HOPS = 2            # 关系跳数上限
HOP_DECAY = 0.6         # 每跳衰减：0.6^hop
FANOUT = 10             # 每个实体每跳最多展开的关系数（按 weight DESC，防星型爆炸）
GRAPH_CHUNK_LIMIT = 40  # 图候选切片上限
# 送进种子查询的 token 上限：每个 token 会展开成 3 个 LIKE 条件，放太多既慢又噪声大。
_SEED_TOKEN_LIMIT = 24
# LIKE 的转义符：token 里可能出现 `%` / `_`，不转义会被当通配符（见 _like_escape）。
_LIKE_ESCAPE = "\\"
# 间接证据的 RRF 权重低于直接命中：图路是「由实体关系推出来的」，不是字面/语义命中。
GRAPH_RRF_WEIGHT = 0.5

# 注入预算与 `memory.inject_budget_tokens` 分开存：两本账分开，一方变长不会把另一方
# 挤没（口径同 db/settings.py 的 get_memory_settings 注释）。
BUDGET_SETTING_KEY = "knowledge.inject_budget_tokens"
DEFAULT_BUDGET_TOKENS = 1200

# via 的确定性优先级：分数相同取靠前者（直接证据优先于图扩展）。
_VIA_ORDER = ("fts", "vec", "graph:1", "graph:2")


@dataclass
class KHit:
    chunk_id: str
    doc_id: str
    heading: str
    content: str
    char_start: int
    char_end: int
    score: float               # RRF 融合分
    relevance: "float | None"  # 向量余弦；无向量路命中时为 None
    via: str                   # 'fts' | 'vec' | 'graph:1' | 'graph:2'


def inject_budget_tokens() -> int:
    """知识注入的 token 预算（默认 1200；脏值/越界回默认，与记忆侧同一解析口径）。"""
    from db.settings import _int_app_setting

    return _int_app_setting(
        BUDGET_SETTING_KEY, DEFAULT_BUDGET_TOKENS, low=200, high=8000
    )


def _acl_clause(role_id: str) -> "tuple[str, tuple]":
    """`(可直接拼在 WHERE 之后的 SQL 片段, 参数元组)`；片段恒以 ` AND ` 开头。

    没给 role_id 时只放行 global 文档 —— 这是 acl 对「不给角色」的显式语义，不能先
    走 `load_role_scope("")`（它对空角色 fail-closed 返回 'none'，会把全局文档一起挡掉）。
    给了角色就必须走 `load_role_scope`：scope='none' 是显式「不读知识」，恒假命题，
    绝不用 `or` 回落成 'all'。
    """
    rid = (role_id or "").strip()
    if not rid:
        clause, params = _acl.visible_docs_clause(None, _acl.SCOPE_ALL)
    else:
        clause, params = _acl.visible_docs_clause(rid, _acl.load_role_scope(rid))
    return f" AND {clause}", params


# ── 三路召回 ──


def _like_escape(token: str) -> str:
    """LIKE 模式转义：`tokenize` 的英文词允许 `_`（`_WORD_RE` 含下划线），
    不转义就会被当成单字通配符，把 `kube_system` 匹配到 `kubeXsystem` 上。
    """
    out: list[str] = []
    for ch in token:
        if ch in ("%", "_", _LIKE_ESCAPE):
            out.append(_LIKE_ESCAPE)
        out.append(ch)
    return "".join(out)


def _seed_entities(conn, toks: "list[str]", whole: str = "") -> "list[str]":
    """查询串 → 种子实体 id，整串精确命中优先、token 宽松命中兜底。

    为什么不能只拿 token 去等值匹配 `norm_key`：`norm_key` 是「NFKC + lower + 去全部
    空白与标点」的**整串**（`nginx.conf` → `nginxconf`），而 `tokenize` 产出的是
    **切碎的词**（`['nginx', 'conf']`）。两者只在「实体名恰好是单个英文缩写」时相等
    —— 中文实体（`变频器` vs `['变频','频器']`）与带点/连字符的运维标识（抽取端
    `candidates.py` 特意放宽正则去捞的 `nginx.conf` / `kube-system`）100% 落空，
    图扩展这一路在真实查询里恒空。

    两档口径：
    - **精确档**：`norm_key` 等于**整串查询**的 norm_key（`whole`），且**只**用整串。
      这是与 norm_key 同口径的真正精确命中，用户问「nginx.conf」就该先命中
      `nginx.conf` 本身。刻意不把 token 的 norm_key 塞进精确档 —— `nginx.conf` 会被
      tokenize 成 `['nginx','conf']`，而邻居实体 `nginx` 的 norm_key 恰好等于 token
      `nginx` 的 norm_key，混进去会把「同为 nginx 前缀的邻居」误判成精确命中并排到
      前面（实测过：整串+token 混用时 `e-relaxed` 反而排在 `e-exact` 前）。
    - **宽松档**：`name` / `norm_key` / `aliases` 对每个 token 做 LIKE，把被切碎的
      标识符与别名捞回来（`可编程控制器` → `PLC`）。

    排序 `exact DESC, mention_count DESC, id`：精确档先占住 SEED_MAX 名额，同档按
    提及数，id 兜底保证结果确定可重放。墓碑（merged / rejected）不进种子。
    """
    whole_key = norm_key(whole)
    if not whole_key and not toks:
        return []
    likes: list[str] = []
    like_params: list[str] = []
    for tok in toks:
        pattern = f"%{_like_escape(tok)}%"
        likes.extend(["name LIKE ? ESCAPE ?", "norm_key LIKE ? ESCAPE ?",
                      "aliases LIKE ? ESCAPE ?"])
        like_params.extend([pattern, _LIKE_ESCAPE] * 3)
    where_parts = ["norm_key = ?"] if whole_key else []
    params: list[str] = [whole_key] if whole_key else []
    if likes:
        where_parts.append("(" + " OR ".join(likes) + ")")
        params.extend(like_params)
    rows = conn.execute(
        "SELECT id, (norm_key = ?) AS exact FROM kb_entities "
        f"WHERE status = 'active' AND ({' OR '.join(where_parts)}) "
        "ORDER BY exact DESC, mention_count DESC, id LIMIT ?",
        (whole_key, *params, SEED_MAX),
    ).fetchall()
    if rows:
        relaxed = sum(1 for r in rows if not r["exact"])
        if relaxed:
            logger.debug(
                "图扩展种子：%d 个精确命中，%d 个靠宽松匹配捞回（token=%s）",
                len(rows) - relaxed, relaxed, toks[:8],
            )
    return [r["id"] for r in rows]


def _graph_hits(query: str, acl_sql: str, acl_params: tuple) -> "list[tuple[str, float, str]]":
    """图扩展路：查询实体 → kb_relations 1–2 跳 → 邻居实体 → kb_mentions → 切片。

    返回 `[(chunk_id, 证据强度, 'graph:1'|'graph:2')]`，按强度降序、id 升序，
    上限 `GRAPH_CHUNK_LIMIT`。ACL 在 SQL 层一并裁剪（后过滤会让 top_k 实际缩水）。
    """
    toks = tokenize(query)[:_SEED_TOKEN_LIMIT]
    if not toks:
        return []

    from db._conn import _get_conn

    conn = _get_conn()
    try:
        seeds = _seed_entities(conn, toks, whole=query)
        if not seeds:
            return []

        # 实体 → (权重, 跳数)。BFS 按跳推进，先到先得：同一实体取最小跳数。
        best: "dict[str, tuple[float, int]]" = {eid: (1.0, 0) for eid in seeds}
        frontier = list(seeds)
        for hop in range(1, MAX_HOPS + 1):
            weight = HOP_DECAY ** hop
            if not frontier:
                break
            # 每跳一条 SQL，而不是每个实体一条：2 跳下来最坏 8 + 80 个实体 = 88 次查询，
            # 图谱一大就是检索路径上最贵的一段。扇出上限改在 Python 里按实体计数，
            # 取的仍是该实体 weight 最高的前 FANOUT 条（行序 weight DESC, id 不变）。
            placeholders = ",".join("?" * len(frontier))
            rows = conn.execute(
                "SELECT src_id, dst_id FROM kb_relations WHERE status = 'active' "
                f"AND (src_id IN ({placeholders}) OR dst_id IN ({placeholders})) "
                "ORDER BY weight DESC, id",
                (*frontier, *frontier),
            ).fetchall()
            in_frontier = set(frontier)
            fanout_used: "dict[str, int]" = {}
            nxt: "list[str]" = []
            for r in rows:
                for near, far in ((r["src_id"], r["dst_id"]), (r["dst_id"], r["src_id"])):
                    if near not in in_frontier:
                        continue
                    if fanout_used.get(near, 0) >= FANOUT:
                        continue
                    fanout_used[near] = fanout_used.get(near, 0) + 1
                    if far not in best:
                        best[far] = (weight, hop)
                        nxt.append(far)
            if not nxt:
                break
            frontier = nxt

        entity_ids = list(best)
        rows = conn.execute(
            "SELECT m.chunk_id AS cid, m.entity_id AS eid, m.weight AS w "
            "FROM kb_mentions m JOIN kb_chunks c ON c.id = m.chunk_id "
            "JOIN kb_documents d ON d.id = c.doc_id "
            f"WHERE m.entity_id IN ({','.join('?' * len(entity_ids))}){acl_sql}",
            (*entity_ids, *acl_params),
        ).fetchall()
    finally:
        conn.close()

    score_of: "dict[str, float]" = {}
    hop_of: "dict[str, int]" = {}
    for r in rows:
        entity_weight, hop = best[r["eid"]]
        s = entity_weight * float(r["w"] or 1.0)
        cid = r["cid"]
        if cid not in score_of or s > score_of[cid]:
            score_of[cid] = s
            hop_of[cid] = hop
    ordered = sorted(score_of.items(), key=lambda kv: (-kv[1], kv[0]))
    # via 词汇表只有两档：种子实体（0 次关系跳）的切片记 graph:1，经关系扩展的一律记
    # graph:2 —— 关系跳数超过 1 之后证据强度已由 0.6^hop 区分，再分档没有信息量。
    return [
        (cid, s, f"graph:{min(hop_of[cid] + 1, 2)}")
        for cid, s in ordered[:GRAPH_CHUNK_LIMIT]
    ]


async def _vec_path(query: str, acl_sql: str, acl_params: tuple, embed_client):
    if embed_client is None:
        return []
    qv = await embed_client.embed_one(query)
    if not qv:
        # embed 不可用 → 宁缺毋滥，不造伪向量（EmbeddingClient 的既有契约）
        return []
    return await asyncio.to_thread(
        store.vec_search, _kvec.pack_vec(qv), _RECALL_LIMIT, acl_sql, acl_params
    )


def _pick_via(contrib: "dict[str, float]") -> str:
    """取贡献最大的那一路作为溯源标签；同分按 `_VIA_ORDER` 取靠前者。"""
    return max(_VIA_ORDER, key=lambda v: (contrib.get(v, 0.0), -_VIA_ORDER.index(v)))


async def search(
    query: str,
    *,
    role_id: str = "",
    top_k: int = 8,
    min_cosine: float = MIN_COSINE,
    embed_client=None,
) -> "list[KHit]":
    """三路并行召回 → RRF(k=60) 融合 → 余弦下限 → 相对断层截尾。"""
    q = (query or "").strip()
    if not q:
        return []
    acl_sql, acl_params = _acl_clause(role_id)

    fts, vec, graph = await asyncio.gather(
        asyncio.to_thread(store.fts_hits, q, _RECALL_LIMIT, acl_sql, acl_params),
        _vec_path(q, acl_sql, acl_params, embed_client),
        asyncio.to_thread(_graph_hits, q, acl_sql, acl_params),
        return_exceptions=True,
    )
    # 任一路失败独立降级：另两路照常融合，检索是增强信息，不能一路挂就整条不通。
    if isinstance(fts, BaseException):
        logger.warning("知识库 FTS 检索失败: %s", fts)
        fts = []
    if isinstance(vec, BaseException):
        logger.warning("知识库向量检索失败: %s", vec)
        vec = []
    if isinstance(graph, BaseException):
        logger.warning("知识库图扩展检索失败: %s", graph)
        graph = []

    rrf: "dict[str, float]" = {}
    rel: "dict[str, float]" = {}
    contrib: "dict[str, dict[str, float]]" = {}
    for weight, kind, lst in (
        (1.0, "fts", fts),
        (1.0, "vec", vec),
        (GRAPH_RRF_WEIGHT, "graph", graph),
    ):
        for rank, item in enumerate(lst or []):
            cid, val = item[0], item[1]
            c = weight / (_RRF_K + rank + 1)
            rrf[cid] = rrf.get(cid, 0.0) + c
            label = item[2] if kind == "graph" else kind
            per = contrib.setdefault(cid, {})
            per[label] = per.get(label, 0.0) + c
            if kind == "vec":
                rel[cid] = float(val)

    order = sorted(rrf.items(), key=lambda kv: (-kv[1], kv[0]))
    if vec:
        # 绝对下限只卡向量分（有向量路时）；fts-only 命中保留（关键词精确场景）
        order = [(c, s) for c, s in order if rel.get(c) is None or rel[c] >= min_cosine]

    # 断层截尾：相邻 RRF 相对头部差距 >0.15 处截断，防凑数注入
    cut: "list[str]" = []
    if order:
        top = order[0][1]
        for i, (cid, s) in enumerate(order):
            if i > 0 and top > 0 and (order[i - 1][1] - s) / top > GAP_RATIO:
                break
            cut.append(cid)
            if len(cut) >= top_k:
                break
    if not cut:
        return []

    rows = await asyncio.to_thread(store.get_chunks, cut, acl_sql, acl_params)
    by_id = {r["id"]: r for r in rows}
    hits: "list[KHit]" = []
    for cid in cut:
        r = by_id.get(cid)
        if not r:
            continue
        hits.append(KHit(
            chunk_id=cid,
            doc_id=r["doc_id"],
            heading=r.get("heading") or "",
            content=r["content"],
            char_start=int(r.get("char_start") or 0),
            char_end=int(r.get("char_end") or 0),
            score=rrf[cid],
            relevance=rel.get(cid),
            via=_pick_via(contrib.get(cid, {})),
        ))
    return hits


def render_line(hit: KHit) -> str:
    """单条注入行：`[kb:{chunk_id}] ({heading}) {content}`；无标题省掉括号。"""
    head = f"[kb:{hit.chunk_id}]"
    if hit.heading:
        head += f" ({hit.heading})"
    return f"{head} {hit.content}"


async def retrieve_for_injection(
    query: str,
    *,
    role_id: str = "",
    embed_client=None,
    max_items: int = 5,
    budget_tokens: "int | None" = None,
) -> "list[str]":
    """预检索注入通道：渲染行 + token 预算裁剪 + 仅对实际注入者计热度。

    命中只写 `kb_chunks.hit_count` / `last_hit_at`，**绝不写 `memories.use_count`**
    —— 那是记忆域淘汰/衰减的输入，与知识库无关。
    """
    budget = DEFAULT_BUDGET_TOKENS if budget_tokens is None else int(budget_tokens)
    hits = await search(
        query, role_id=role_id, top_k=max_items * 2, embed_client=embed_client
    )
    lines: "list[str]" = []
    injected_ids: "list[str]" = []
    used = 0
    for h in hits:
        line = render_line(h)
        t = estimate_tokens(line)
        if used + t > budget:
            # continue 而非 break：命中按相关性降序但长短不定，前面一条超预算不代表
            # 后面都超（同 retriever.retrieve_for_injection 的语义）。
            continue
        lines.append(line)
        injected_ids.append(h.chunk_id)
        used += t
        if len(lines) >= max_items:
            break
    if injected_ids:
        await asyncio.to_thread(store.mark_chunks_hit, injected_ids)
    return lines
