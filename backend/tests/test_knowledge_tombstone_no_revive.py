"""墓碑实体不复活：合并 / 驳回是人工结论，后续抽取不得把它们悄悄推翻。

守三件事：
1. `add_mentions` 拒绝往 merged / rejected 实体挂提及（返回 0，mention_count 不动）；
2. `upsert_entity` 撞上已合并的 norm_key 时返回存活目标（`merged_into`），新证据落在活着的
   那个实体上，而不是给墓碑加数；
3. `upsert_entity` 撞上已驳回的 norm_key 时原样返回该 id，status / mention_count / aliases
   都不被改写。
"""
from __future__ import annotations

import pytest

import database as db
from knowledge import graph_store

DOC = "doc-tomb"
CHUNK = "chunk-tomb"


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
        conn.commit()
    finally:
        conn.close()
    return base_db


def _mention(surface="k8s"):
    return {"chunk_id": CHUNK, "doc_id": DOC, "surface": surface, "offset": 0}


def _row(entity_id):
    conn = db._get_conn()
    try:
        return dict(conn.execute("SELECT * FROM kb_entities WHERE id = ?", (entity_id,)).fetchone())
    finally:
        conn.close()


def test_rejected_entity_refuses_new_mentions(kb):
    eid = graph_store.upsert_entity("K8s", mention_count=1)
    assert graph_store.reject_entity(eid, actor="user")
    assert graph_store.add_mentions(eid, [_mention()]) == 0
    assert graph_store.entity_mentions(eid) == []
    assert _row(eid)["mention_count"] == 1


def test_merged_entity_refuses_new_mentions(kb):
    src = graph_store.upsert_entity("K8s")
    dst = graph_store.upsert_entity("Kubernetes")
    graph_store.merge_entities(src, dst, actor="user")
    assert graph_store.add_mentions(src, [_mention()]) == 0
    assert graph_store.entity_mentions(src) == []


def test_upsert_on_merged_name_redirects_to_survivor(kb):
    src = graph_store.upsert_entity("K8s")
    dst = graph_store.upsert_entity("Kubernetes")
    graph_store.merge_entities(src, dst, actor="user")

    got = graph_store.upsert_entity("k8s", mention_count=1)
    assert got == dst
    assert graph_store.add_mentions(got, [_mention()]) == 1
    assert _row(src)["status"] == graph_store.STATUS_MERGED
    assert _row(src)["mention_count"] == 0
    assert len(graph_store.entity_mentions(dst)) == 1


def test_upsert_on_rejected_name_changes_nothing(kb):
    eid = graph_store.upsert_entity("K8s", aliases=["kube"], mention_count=2)
    assert graph_store.reject_entity(eid, actor="user")
    before = _row(eid)

    got = graph_store.upsert_entity("K8s", aliases=["新别名"], mention_count=5, confidence=0.9)
    assert got == eid
    after = _row(eid)
    assert after["status"] == graph_store.STATUS_REJECTED
    assert after["mention_count"] == before["mention_count"]
    assert after["aliases"] == before["aliases"]
    assert after["confidence"] == before["confidence"]
