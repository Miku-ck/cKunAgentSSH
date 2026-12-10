"""`graph_store.graph()` 的 hops 语义：种子只占一半预算，外扩真的会发生。

曾有的缺陷：种子按 `limit` 取，`len(ids) >= limit` 立刻成立 → 外扩循环第一轮就 break，
`hops` 是死参数（前端传 hops=1 / 2 / 3 结果完全一样）。

钉住三件事：
1. hops > 0 时结果里出现「不在种子里」的实体；
2. hops=0 只有种子；
3. 总数不超过 limit（这一屏最多画多少实体的上限不能被外扩突破）。
"""
from __future__ import annotations

import pytest

import database as db
from knowledge import graph_store

DOC = "doc-hops"
CHUNK = "chunk-hops"


@pytest.fixture
def kb(base_db):
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_documents (id, title, source_type, status, visibility) "
            "VALUES (?,?, 'manual', 'ready', 'global')",
            (DOC, DOC),
        )
        conn.execute(
            "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?, 0, '正文')",
            (CHUNK, DOC),
        )
        # 链式关系：e0—e1—e2—e3，mention_count 递减 → 种子是 e0（及 e1，取决于 limit）
        for i in range(4):
            conn.execute(
                "INSERT INTO kb_entities (id, name, norm_key, mention_count, status) "
                "VALUES (?,?,?,?, 'active')",
                (f"e{i}", f"实体{i}", f"实体{i}", 10 - i),
            )
            conn.execute(
                "INSERT INTO kb_mentions (entity_id, chunk_id, doc_id, surface, offset) "
                "VALUES (?,?,?,?,0)",
                (f"e{i}", CHUNK, DOC, f"实体{i}"),
            )
        for i in range(3):
            conn.execute(
                "INSERT INTO kb_relations (id, src_id, dst_id, rel_type, weight, status) "
                "VALUES (?,?,?, '依赖', 0.9, 'active')",
                (f"r{i}", f"e{i}", f"e{i + 1}"),
            )
            conn.execute(
                "INSERT INTO kb_relation_evidence (relation_id, chunk_id, snippet, confidence) "
                "VALUES (?,?, '证据', 0.9)",
                (f"r{i}", CHUNK),
            )
        conn.commit()
    finally:
        conn.close()
    return base_db


def _ids(hops: int, limit: int = 2):
    return {e["id"] for e in graph_store.graph(hops=hops, limit=limit)["entities"]}


def test_hops_zero_returns_seeds_only(kb):
    assert _ids(hops=0, limit=2) == {"e0", "e1"}


def test_hops_one_expands_beyond_seeds(kb):
    got = _ids(hops=1, limit=4)
    assert "e2" in got, "hops=1 必须扩出种子之外的实体"
    assert "e3" not in got, "两跳外的实体不该在 hops=1 时出现"


def test_hops_two_reaches_further(kb):
    assert "e3" in _ids(hops=2, limit=4)


def test_result_never_exceeds_limit(kb):
    assert len(_ids(hops=3, limit=3)) <= 3
