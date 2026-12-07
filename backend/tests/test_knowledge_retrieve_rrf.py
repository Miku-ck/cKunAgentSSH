"""知识库检索融合：三路召回次序、阈值与裁剪语义。

守五件事：
1. 三路融合次序 —— RRF(k=60) 下图路权重 0.5，间接证据排在直接命中之后；
2. 余弦下限 0.3 —— 只在有向量路时卡，fts-only 命中保留；
3. 相对断层 0.15 截尾 —— 相邻分差相对头部超过 0.15 处截断，防凑数注入；
4. 预算裁剪是 `continue` 不是 `break` —— 前面一条超预算不代表后面都超；
5. 任一路失败独立降级 —— 向量路挂掉仍返回 FTS 命中。

融合用例把三路召回 monkeypatch 成固定输入（RRF 分必须逐位可算），真库只负责
`store.get_chunks` 取回行与 ACL；图扩展 SQL 另有一组真库用例。
"""
from __future__ import annotations

import pytest

from agent.cost_tracker import estimate_tokens
from knowledge import retrieve

QUERY = "nginx 重启"


class FakeEmbed:
    """确定性 embedding：按字符桶出向量。同串恒同值，不同串大概率不同。"""

    def __init__(self, dim: int = 16, fail: bool = False):
        self.dim = dim
        self.fail = fail
        self.calls: list[list[str]] = []

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for ch in text:
            vec[ord(ch) % self.dim] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    async def embed(self, texts: list[str]):
        self.calls.append(list(texts))
        if self.fail:
            return None
        return [self._vec(t) for t in texts]

    async def embed_one(self, text: str):
        vecs = await self.embed([text])
        return vecs[0] if vecs else None


class BoomEmbed:
    """embed 抛异常：验证向量路失败时另两路照常融合。"""

    async def embed_one(self, text: str):
        raise RuntimeError("embedding 端点炸了")


@pytest.fixture
def kb(base_db):
    from knowledge import store

    store.reset_flags()
    yield base_db
    store.reset_flags()


def _seed(texts: "list[str]", *, heading: str = "排障") -> "list[str]":
    """落一篇 ready / global 文档，返回按入参顺序的切片 id。"""
    from knowledge import store

    doc_id = store.create_document(
        source_type="manual", title="运维手册", status="ready", visibility="global"
    )
    return store.replace_chunks(
        doc_id,
        [
            {
                "ord": i,
                "heading": heading,
                "content": text,
                "char_start": 0,
                "char_end": len(text),
            }
            for i, text in enumerate(texts)
        ],
    )


def _patch(monkeypatch, *, fts=(), vec=(), graph=()):
    from knowledge import store

    monkeypatch.setattr(store, "fts_hits", lambda *a, **k: list(fts))
    monkeypatch.setattr(store, "vec_search", lambda *a, **k: list(vec))
    monkeypatch.setattr(retrieve, "_graph_hits", lambda *a, **k: list(graph))


def _ids(hits) -> "list[str]":
    return [h.chunk_id for h in hits]


# ── 1. 三路融合次序 ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_graph_path_reweights_survivors(kb, monkeypatch):
    """三路同序时图路把头部两条顶上去，第三条被断层截尾；去掉图路则三条全留。"""
    x, y, z = _seed(["甲", "乙", "丙"])
    _patch(
        monkeypatch,
        fts=[(x, 3.0), (y, 2.0), (z, 1.0)],
        vec=[(x, 0.9), (y, 0.8), (z, 0.7)],
        graph=[(x, 1.0, "graph:1"), (y, 0.6, "graph:2")],
    )
    hits = await retrieve.search(QUERY, embed_client=FakeEmbed())
    assert _ids(hits) == [x, y], "图路加权后 z 与头部差距超过 0.15，应被截尾"

    _patch(
        monkeypatch,
        fts=[(x, 3.0), (y, 2.0), (z, 1.0)],
        vec=[(x, 0.9), (y, 0.8), (z, 0.7)],
        graph=[],
    )
    hits = await retrieve.search(QUERY, embed_client=FakeEmbed())
    assert _ids(hits) == [x, y, z], "没有图路时三条分数相邻，全部保留"


@pytest.mark.asyncio
async def test_graph_rrf_weight_is_half(kb, monkeypatch):
    """图路 RRF 权重 0.5：纯图证据的贡献恰好是同位次直接命中的一半。"""
    g1, g2 = _seed(["一跳证据", "两跳证据"])
    _patch(monkeypatch, graph=[(g1, 1.0, "graph:1"), (g2, 1.0, "graph:2")])
    hits = {h.chunk_id: h for h in await retrieve.search(QUERY)}
    assert hits[g1].score == pytest.approx(0.5 / 61)
    assert hits[g2].score == pytest.approx(0.5 / 62)


@pytest.mark.asyncio
async def test_graph_only_evidence_loses_to_direct_hit(kb, monkeypatch):
    """间接证据权重低于直接命中：与直接命中并列时，纯图候选被断层截尾。"""
    direct, indirect = _seed(["直接命中", "间接证据"])
    _patch(monkeypatch, fts=[(direct, 1.0)], graph=[(indirect, 1.0, "graph:1")])
    hits = await retrieve.search(QUERY)
    assert _ids(hits) == [direct]


@pytest.mark.asyncio
async def test_rrf_uses_k_60(kb, monkeypatch):
    """RRF 常量钉死 k=60：第 n 名贡献 1/(60+n+1)。"""
    a, b = _seed(["甲", "乙"])
    _patch(monkeypatch, fts=[(a, 1.0), (b, 1.0)])
    hits = {h.chunk_id: h for h in await retrieve.search(QUERY)}
    assert hits[a].score == pytest.approx(1 / 61)
    assert hits[b].score == pytest.approx(1 / 62)


# ── 2. 溯源 via ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_via_marks_the_dominant_path(kb, monkeypatch):
    fts_hit, vec_hit, g1, g2 = _seed(["词法", "语义", "一跳", "两跳"])
    _patch(monkeypatch, fts=[(fts_hit, 1.0)], vec=[(vec_hit, 0.9)])
    hits = {h.chunk_id: h for h in await retrieve.search(QUERY, embed_client=FakeEmbed())}
    assert hits[fts_hit].via == "fts"
    assert hits[vec_hit].via == "vec"

    _patch(monkeypatch, graph=[(g1, 1.0, "graph:1"), (g2, 0.6, "graph:2")])
    hits = {h.chunk_id: h for h in await retrieve.search(QUERY)}
    assert hits[g1].via == "graph:1"
    assert hits[g2].via == "graph:2"


@pytest.mark.asyncio
async def test_via_prefers_direct_evidence_on_tie(kb, monkeypatch):
    """同一 chunk 被多路命中且贡献相同时，via 取直接证据（fts 优先于 vec）。"""
    cid = _seed(["既词法又语义"])[0]
    _patch(monkeypatch, fts=[(cid, 5.0)], vec=[(cid, 0.9)])
    (hit,) = await retrieve.search(QUERY, embed_client=FakeEmbed())
    assert hit.via == "fts"
    assert hit.relevance == pytest.approx(0.9)


@pytest.mark.asyncio
async def test_hit_carries_document_offsets(kb, monkeypatch):
    """证据溯源：doc_id / heading / char_start / char_end 必须随命中带出。"""
    (cid,) = _seed(["重启 nginx 服务"], heading="排障 > 重启")
    _patch(monkeypatch, fts=[(cid, 1.0)])
    (hit,) = await retrieve.search(QUERY)
    assert hit.chunk_id == cid
    assert hit.doc_id.startswith("kd-")
    assert hit.heading == "排障 > 重启"
    assert (hit.char_start, hit.char_end) == (0, len("重启 nginx 服务"))


# ── 3. 余弦下限 0.3 ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_min_cosine_drops_low_similarity_even_with_fts_hit(kb, monkeypatch):
    """有向量路时余弦 < 0.3 的切片一律丢，哪怕它同时被关键词命中。"""
    weak, strong = _seed(["弱相关", "强相关"])
    _patch(monkeypatch, fts=[(weak, 5.0)], vec=[(weak, 0.2), (strong, 0.9)])
    hits = await retrieve.search(QUERY, embed_client=FakeEmbed())
    assert _ids(hits) == [strong]


@pytest.mark.asyncio
async def test_min_cosine_is_0_3_by_default(kb, monkeypatch):
    assert retrieve.MIN_COSINE == 0.3
    low, high = _seed(["刚好下面", "刚好上面"])
    _patch(monkeypatch, vec=[(low, 0.29), (high, 0.31)])
    hits = await retrieve.search(QUERY, embed_client=FakeEmbed())
    assert _ids(hits) == [high]


@pytest.mark.asyncio
async def test_fts_only_hit_survives_cosine_floor(kb, monkeypatch):
    """没被向量路召回的切片没有余弦值，关键词精确命中必须保留。"""
    fts_only, vec_hit = _seed(["关键词精确", "语义近似"])
    _patch(monkeypatch, fts=[(fts_only, 5.0)], vec=[(vec_hit, 0.9)])
    hits = {h.chunk_id: h for h in await retrieve.search(QUERY, embed_client=FakeEmbed())}
    assert fts_only in hits
    assert hits[fts_only].relevance is None


# ── 4. 断层 0.15 截尾 ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_gap_truncation_drops_distant_tail(kb, monkeypatch):
    """双路命中与单路命中之间是断崖（>0.15），尾部整段截掉。"""
    head, tail = _seed(["头部", "尾部"])
    _patch(monkeypatch, fts=[(head, 5.0), (tail, 4.0)], vec=[(head, 0.9)])
    hits = await retrieve.search(QUERY, embed_client=FakeEmbed())
    assert _ids(hits) == [head]


@pytest.mark.asyncio
async def test_gap_keeps_neighbours_within_threshold(kb, monkeypatch):
    """相邻两条分差只有 1.6%（<0.15），不截尾。"""
    a, b = _seed(["甲", "乙"])
    _patch(monkeypatch, fts=[(a, 5.0), (b, 4.0)], vec=[(a, 0.9), (b, 0.9)])
    hits = await retrieve.search(QUERY, embed_client=FakeEmbed())
    assert _ids(hits) == [a, b]
    assert retrieve.GAP_RATIO == 0.15


@pytest.mark.asyncio
async def test_top_k_caps_result(kb, monkeypatch):
    ids = _seed([f"第{i}条" for i in range(8)])
    _patch(monkeypatch, fts=[(cid, 1.0) for cid in ids])
    hits = await retrieve.search(QUERY, top_k=3)
    assert len(hits) == 3


# ── 5. token 预算裁剪（continue 语义）───────────────────────────────────────


@pytest.mark.asyncio
async def test_budget_trim_keeps_later_short_hits(kb, monkeypatch):
    """超预算的切片 continue 跳过：long-2 之后的 short-2 仍要注入。"""
    long_text = "日志" * 400
    short_text = "重启服务。"
    l1, s1, l2, s2 = _seed([long_text, short_text, long_text, short_text])
    _patch(monkeypatch, fts=[(l1, 9.0), (s1, 8.0), (l2, 7.0), (s2, 6.0)])
    budget = estimate_tokens(f"[kb:{s1}] (排障) {short_text}") * 2 + 10

    lines = await retrieve.retrieve_for_injection(QUERY, budget_tokens=budget)
    assert len(lines) == 2
    assert f"[kb:{s1}]" in lines[0]
    assert f"[kb:{s2}]" in lines[1]
    assert f"[kb:{l1}]" not in "".join(lines)
    assert f"[kb:{l2}]" not in "".join(lines)


@pytest.mark.asyncio
async def test_budget_trim_marks_only_injected_chunks(kb, monkeypatch):
    """命中计数只写实际注入的切片，且写的是 kb_chunks.hit_count，不碰 memories。"""
    import database as db

    long_text = "日志" * 400
    l1, s1 = _seed([long_text, "重启服务。"])
    _patch(monkeypatch, fts=[(l1, 9.0), (s1, 8.0)])
    await retrieve.retrieve_for_injection(QUERY, budget_tokens=60)

    conn = db._get_conn()
    try:
        counts = {
            r["id"]: r["hit_count"]
            for r in conn.execute("SELECT id, hit_count FROM kb_chunks").fetchall()
        }
        memory_rows = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    finally:
        conn.close()
    assert counts[s1] == 1
    assert counts[l1] == 0
    assert memory_rows == 0, "知识检索不得写 memories"


@pytest.mark.asyncio
async def test_budget_defaults_to_setting_key(kb, monkeypatch):
    import database as db

    assert retrieve.BUDGET_SETTING_KEY == "knowledge.inject_budget_tokens"
    assert retrieve.DEFAULT_BUDGET_TOKENS == 1200
    assert retrieve.inject_budget_tokens() == 1200

    db.set_app_setting(retrieve.BUDGET_SETTING_KEY, "3000")
    assert retrieve.inject_budget_tokens() == 3000
    db.set_app_setting(retrieve.BUDGET_SETTING_KEY, "不是数字")
    assert retrieve.inject_budget_tokens() == 1200


# ── 6. 任一路失败独立降级 ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_vec_failure_still_returns_fts_hits(kb, monkeypatch):
    (cid,) = _seed(["重启 nginx 服务"])
    _patch(monkeypatch, fts=[(cid, 5.0)])
    hits = await retrieve.search(QUERY, embed_client=BoomEmbed())
    assert _ids(hits) == [cid]


@pytest.mark.asyncio
async def test_embed_unavailable_returns_fts_hits(kb, monkeypatch):
    """embed 返回 None = 宁缺毋滥不造伪向量，退化成 FTS-only 而不是空结果。"""
    (cid,) = _seed(["重启 nginx 服务"])
    _patch(monkeypatch, fts=[(cid, 5.0)])
    assert _ids(await retrieve.search(QUERY, embed_client=FakeEmbed(fail=True))) == [cid]
    assert _ids(await retrieve.search(QUERY, embed_client=None)) == [cid]


@pytest.mark.asyncio
async def test_fts_failure_still_returns_vec_hits(kb, monkeypatch):
    from knowledge import store

    (cid,) = _seed(["重启 nginx 服务"])

    def _boom(*a, **k):
        raise RuntimeError("kb_chunk_fts 炸了")

    monkeypatch.setattr(store, "fts_hits", _boom)
    monkeypatch.setattr(store, "vec_search", lambda *a, **k: [(cid, 0.9)])
    monkeypatch.setattr(retrieve, "_graph_hits", lambda *a, **k: [])
    assert _ids(await retrieve.search(QUERY, embed_client=FakeEmbed())) == [cid]


@pytest.mark.asyncio
async def test_empty_query_short_circuits(kb):
    assert await retrieve.search("") == []
    assert await retrieve.search("   ") == []


# ── 7. 图扩展 SQL（真库）────────────────────────────────────────────────────


def _seed_graph(chunk_ids: "list[str]", doc_id: str) -> None:
    import database as db

    conn = db._get_conn()
    try:
        for eid, name in (("e-nginx", "nginx"), ("e-systemd", "systemd"), ("e-log", "log")):
            conn.execute(
                "INSERT INTO kb_entities (id, name, norm_key, status) VALUES (?,?,?, 'active')",
                (eid, name, name),
            )
        conn.execute(
            "INSERT INTO kb_relations (id, src_id, dst_id, rel_type, weight, status) "
            "VALUES ('r-1', 'e-nginx', 'e-systemd', 'depends_on', 0.9, 'active')"
        )
        conn.execute(
            "INSERT INTO kb_relations (id, src_id, dst_id, rel_type, weight, status) "
            "VALUES ('r-2', 'e-systemd', 'e-log', 'writes', 0.8, 'active')"
        )
        for eid, cid in zip(("e-nginx", "e-systemd", "e-log"), chunk_ids):
            conn.execute(
                "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface, weight) "
                "VALUES (?,?,?,?,1.0)",
                (eid, cid, doc_id, eid),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_graph_sql_walks_two_hops_with_decay(kb, monkeypatch):
    from knowledge import store

    doc_id = store.create_document(
        source_type="manual", title="图谱", status="ready", visibility="global"
    )
    ids = store.replace_chunks(
        doc_id,
        [{"ord": i, "content": f"切片{i}"} for i in range(3)],
    )
    _seed_graph(ids, doc_id)
    monkeypatch.setattr(store, "fts_hits", lambda *a, **k: [])
    monkeypatch.setattr(store, "vec_search", lambda *a, **k: [])

    hits = await retrieve.search("nginx")
    assert _ids(hits) == ids, "种子实体的切片排第一，两跳邻居按 0.6^hop 递减"
    assert [h.via for h in hits] == ["graph:1", "graph:2", "graph:2"]


@pytest.mark.asyncio
async def test_graph_fanout_caps_star_explosion(kb, monkeypatch):
    """星型爆炸防护：每个实体每跳只展开 weight 最高的 FANOUT 条关系。"""
    import database as db
    from knowledge import store

    doc_id = store.create_document(
        source_type="manual", title="星型", status="ready", visibility="global"
    )
    ids = store.replace_chunks(doc_id, [{"ord": i, "content": f"切片{i}"} for i in range(30)])
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_entities (id, name, norm_key, status) "
            "VALUES ('e-nginx', 'nginx', 'nginx', 'active')"
        )
        for i in range(30):
            conn.execute(
                "INSERT INTO kb_entities (id, name, norm_key, status) VALUES (?,?,?, 'active')",
                (f"e-n{i}", f"n{i}", f"n{i}"),
            )
            conn.execute(
                "INSERT INTO kb_relations (id, src_id, dst_id, rel_type, weight, status) "
                "VALUES (?, 'e-nginx', ?, 'rel', ?, 'active')",
                (f"r-{i}", f"e-n{i}", i / 100.0),
            )
            conn.execute(
                "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface, weight) "
                "VALUES (?,?,?,?,?)",
                (f"e-n{i}", ids[i], doc_id, f"n{i}", (i + 1) / 100.0),
            )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(store, "fts_hits", lambda *a, **k: [])
    monkeypatch.setattr(store, "vec_search", lambda *a, **k: [])
    hits = await retrieve.search("nginx", top_k=40)
    assert len(hits) == retrieve.FANOUT
    # weight 最高的 10 条（i=29..20）被展开，其余被扇出上限挡住
    assert _ids(hits) == [ids[i] for i in range(29, 19, -1)]


@pytest.mark.asyncio
async def test_graph_candidates_capped(kb, monkeypatch):
    assert retrieve.GRAPH_CHUNK_LIMIT == 40
    assert retrieve.SEED_MAX == 8
    assert retrieve.MAX_HOPS == 2
    assert retrieve.HOP_DECAY == 0.6
