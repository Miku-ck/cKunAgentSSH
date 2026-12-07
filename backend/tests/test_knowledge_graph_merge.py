"""知识图谱写入与人工校正的确定性契约（`knowledge/graph_store.py`）。

守五件事：
1. `norm_key` 归一化口径 —— 大小写 / 全角 / 空白 / 标点不同也算同一实体；
2. 冲突合并是确定性的（不调模型）：同一 norm_key 只留一行，别名按 norm_key 去重，
   mention_count 只随真正新插入的 mention 增长；
3. `merge` 把 mentions / relations / 证据 / 视角全部改挂到目标，源实体留墓碑；
4. 每个破坏性动作都写 `kb_audit`（合并 / 驳回 / 改字段 / 合并建议）；
5. 规模闸超限**显式报错**，不静默丢弃。

真库用例的 DDL 单一来源是 `database.init_db` 挂的 `db/knowledge_schema.py`（本文件不抄建表 SQL）。
"""
import pytest

import database as db
from knowledge import graph_store

DOC_GLOBAL = "doc-global"
DOC_ROLE_B = "doc-role-b"
ROLE_A = "role-a"
ROLE_B = "role-b"


@pytest.fixture
def kb(base_db):
    """真库 + 两篇文档（global / role 白名单）+ 三个切片 + 两个角色。"""
    conn = db._get_conn()
    try:
        for doc_id, visibility in ((DOC_GLOBAL, "global"), (DOC_ROLE_B, "role")):
            conn.execute(
                "INSERT INTO kb_documents (id, title, source_type, status, visibility) "
                "VALUES (?,?,?,?,?)",
                (doc_id, doc_id, "manual", "ready", visibility),
            )
        for chunk_id, doc_id, text in (
            ("chunk-g1", DOC_GLOBAL, "nginx.conf 依赖 kube-system"),
            ("chunk-g2", DOC_GLOBAL, "systemd-resolved 由 kube-system 托管"),
            ("chunk-b1", DOC_ROLE_B, "内网只在 role-b 的白名单里"),
        ):
            conn.execute(
                "INSERT INTO kb_chunks (id, doc_id, ord, content) VALUES (?,?,?,?)",
                (chunk_id, doc_id, 0, text),
            )
        for role_id, scope in ((ROLE_A, "all"), (ROLE_B, "whitelist")):
            conn.execute(
                "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES (?,?,?)",
                (role_id, role_id, scope),
            )
        conn.execute(
            "INSERT INTO kb_role_docs (role_id, doc_id) VALUES (?,?)", (ROLE_B, DOC_ROLE_B)
        )
        conn.commit()
    finally:
        conn.close()
    return base_db


def _mention(entity_id, chunk_id="chunk-g1", surface="nginx.conf", offset=0):
    return {"chunk_id": chunk_id, "doc_id": DOC_GLOBAL, "surface": surface, "offset": offset}


# ── 归一化键 ──


def test_norm_key_folds_case_width_whitespace_and_punctuation():
    assert graph_store.norm_key(" Nginx.Conf ") == "nginxconf"
    assert graph_store.norm_key("nginx conf") == graph_store.norm_key("NGINX-CONF")
    assert graph_store.norm_key("kube_system") == graph_store.norm_key("kube-system")
    # NFKC：全角字母与半角同键
    assert graph_store.norm_key("ＮＧＩＮＸ") == graph_store.norm_key("nginx")
    assert graph_store.norm_key("北京 大学") == graph_store.norm_key("北京大学")
    assert graph_store.norm_key("   ") == ""
    assert graph_store.norm_key("!!!") == ""


def test_empty_norm_key_is_rejected(kb):
    with pytest.raises(ValueError):
        graph_store.upsert_entity("  ...  ")


# ── 冲突合并与别名 ──


def test_same_norm_key_merges_into_one_row(kb):
    first = graph_store.upsert_entity("Nginx.conf", type="config", mention_count=1)
    second = graph_store.upsert_entity("nginx conf", type="config", mention_count=2)
    assert first == second
    conn = db._get_conn()
    try:
        rows = conn.execute("SELECT mention_count FROM kb_entities").fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert rows[0]["mention_count"] == 3


def test_aliases_are_deduped_by_norm_key_and_exclude_the_name(kb):
    eid = graph_store.upsert_entity(
        "nginx.conf", aliases=["NGINX.conf", "nginx conf", "  ", "Nginx 配置文件"]
    )
    entity = graph_store.get_entity(eid)
    assert entity["aliases"] == ["Nginx 配置文件"]

    # 「nginx-conf」归一化后与实体名同键 → 不算别名；「nginxd」是新写法 → 追加
    graph_store.upsert_entity("nginx.conf", aliases=["nginx-conf", "nginxd"])
    assert graph_store.get_entity(eid)["aliases"] == ["Nginx 配置文件", "nginxd"]
    # 同一别名的另一种写法（大小写 / 空白不同）不产生第二行
    graph_store.upsert_entity("nginx.conf", aliases=["nginx 配置文件"])
    assert graph_store.get_entity(eid)["aliases"] == ["Nginx 配置文件", "nginxd"]


def test_mentions_drive_mention_count_and_replay_is_idempotent(kb):
    eid = graph_store.upsert_entity("nginx.conf")
    assert graph_store.add_mentions(eid, [_mention(eid)]) == 1
    assert graph_store.get_entity(eid)["mention_count"] == 1
    # UNIQUE(entity_id, chunk_id, surface)：重放不新增行，也不给计数翻倍
    assert graph_store.add_mentions(eid, [_mention(eid)]) == 0
    assert graph_store.get_entity(eid)["mention_count"] == 1

    assert graph_store.add_mentions(
        eid, [_mention(eid, chunk_id="chunk-g2", offset=3)]
    ) == 1
    assert graph_store.get_entity(eid)["mention_count"] == 2


def test_confidence_takes_max_and_default_type_can_be_specialised(kb):
    eid = graph_store.upsert_entity("nginx.conf", type="concept", confidence=0.4)
    graph_store.upsert_entity("nginx.conf", type="config", confidence=0.3)
    entity = graph_store.get_entity(eid)
    assert entity["confidence"] == pytest.approx(0.4)
    assert entity["type"] == "config"
    # 具体类型不被后来的缺省类型覆盖
    graph_store.upsert_entity("nginx.conf", type="concept", confidence=0.9)
    entity = graph_store.get_entity(eid)
    assert entity["type"] == "config"
    assert entity["confidence"] == pytest.approx(0.9)


def test_relation_upsert_merges_weight_and_evidence_count(kb):
    src = graph_store.upsert_entity("nginx.conf")
    dst = graph_store.upsert_entity("kube-system")
    rid = graph_store.upsert_relation(src, dst, "依赖", weight=2.0, confidence=0.4)
    same = graph_store.upsert_relation(src, dst, "依赖", weight=5.0, confidence=0.7)
    assert rid == same
    assert graph_store.add_relation_evidence(
        rid, [{"chunk_id": "chunk-g1", "snippet": "片段", "confidence": 0.7}]
    ) == 1
    # 重放同一证据：不新增行，evidence_count 按实际行数重算而不是累加
    assert graph_store.add_relation_evidence(
        rid, [{"chunk_id": "chunk-g1", "snippet": "片段", "confidence": 0.7}]
    ) == 0
    rel = graph_store.get_relation(rid)
    assert rel["weight"] == pytest.approx(5.0)
    assert rel["confidence"] == pytest.approx(0.7)
    assert rel["evidence_count"] == 1


# ── 人工合并 ──


def _seed_merge_pair():
    src = graph_store.upsert_entity("Nginx 配置", type="config")
    dst = graph_store.upsert_entity("nginx.conf", type="config")
    other = graph_store.upsert_entity("kube-system", type="host")
    graph_store.add_mentions(src, [_mention(src, surface="Nginx 配置")])
    graph_store.add_mentions(dst, [_mention(dst, surface="nginx.conf")])
    rel = graph_store.upsert_relation(src, other, "依赖", weight=3.0, confidence=0.6)
    graph_store.add_relation_evidence(rel, [{"chunk_id": "chunk-g1", "snippet": "证据"}])
    return src, dst, other, rel


def test_merge_repoints_mentions_relations_and_writes_audit(kb):
    src, dst, other, rel = _seed_merge_pair()
    result = graph_store.merge_entities(src, dst, actor="user", reason="同一实体")

    assert result["mentions_moved"] == 1
    assert result["relations_moved"] == 1

    src_row = graph_store.get_entity(src)
    assert src_row["status"] == graph_store.STATUS_MERGED
    assert src_row["merged_into"] == dst
    assert src_row["mention_count"] == 0

    dst_row = graph_store.get_entity(dst)
    assert dst_row["mention_count"] == 2
    assert "Nginx 配置" in dst_row["aliases"]

    moved = graph_store.get_relation(rel)
    assert (moved["src_id"], moved["dst_id"]) == (dst, other)
    assert moved["evidence_count"] == 1

    assert graph_store.entity_mentions(src) == []
    assert len(graph_store.entity_mentions(dst)) == 2

    audit = graph_store.list_audit(entity_type="entity", entity_id=src)
    assert [a["action"] for a in audit] == [graph_store.ACTION_MERGE]
    assert audit[0]["actor"] == "user"
    assert audit[0]["new_value"] == dst
    assert audit[0]["reason"] == "同一实体"


def test_merge_into_existing_relation_folds_evidence(kb):
    src = graph_store.upsert_entity("Nginx 配置", type="config")
    dst = graph_store.upsert_entity("nginx.conf", type="config")
    other = graph_store.upsert_entity("kube-system", type="host")
    rel_a = graph_store.upsert_relation(src, other, "依赖", weight=2.0, confidence=0.5)
    rel_b = graph_store.upsert_relation(dst, other, "依赖", weight=4.0, confidence=0.8)
    graph_store.add_relation_evidence(rel_a, [{"chunk_id": "chunk-g1", "snippet": "A"}])
    graph_store.add_relation_evidence(rel_b, [{"chunk_id": "chunk-g2", "snippet": "B"}])

    graph_store.merge_entities(src, dst)

    assert graph_store.get_relation(rel_a) is None
    folded = graph_store.get_relation(rel_b)
    assert folded["weight"] == pytest.approx(4.0)
    assert folded["confidence"] == pytest.approx(0.8)
    assert folded["evidence_count"] == 2


def test_merge_drops_relation_that_becomes_self_loop(kb):
    src = graph_store.upsert_entity("Nginx 配置", type="config")
    dst = graph_store.upsert_entity("nginx.conf", type="config")
    rel = graph_store.upsert_relation(src, dst, "依赖", weight=1.0)
    graph_store.add_relation_evidence(rel, [{"chunk_id": "chunk-g1", "snippet": "A"}])

    result = graph_store.merge_entities(src, dst)
    assert result["relations_dropped"] == 1
    assert graph_store.get_relation(rel) is None
    assert graph_store.counts()["relations"] == 0


def test_merge_moves_perspectives(kb):
    src = graph_store.upsert_entity("Nginx 配置", type="config")
    dst = graph_store.upsert_entity("nginx.conf", type="config")
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_entity_perspectives (entity_id, role_id, stance, weight) "
            "VALUES (?,?,?,?)",
            (src, ROLE_A, "认为它是配置项", 1.0),
        )
        conn.commit()
    finally:
        conn.close()

    graph_store.merge_entities(src, dst)
    assert graph_store.entity_perspectives(src) == []
    assert [p["role_id"] for p in graph_store.entity_perspectives(dst)] == [ROLE_A]


def test_merge_rejects_invalid_arguments(kb):
    src, dst, _other, _rel = _seed_merge_pair()
    with pytest.raises(ValueError):
        graph_store.merge_entities(src, src)
    with pytest.raises(LookupError):
        graph_store.merge_entities(src, "no-such-entity")
    with pytest.raises(LookupError):
        graph_store.merge_entities("no-such-entity", dst)

    graph_store.merge_entities(src, dst)
    with pytest.raises(ValueError):
        graph_store.merge_entities(src, dst)


# ── 驳回 / 改字段 / 建议 ──


def test_reject_marks_status_without_physical_delete(kb):
    eid = graph_store.upsert_entity("nginx.conf")
    assert graph_store.reject_entity(eid, reason="误抽") is True
    assert graph_store.get_entity(eid)["status"] == graph_store.STATUS_REJECTED
    assert graph_store.reject_entity("no-such-entity") is False

    audit = graph_store.list_audit(entity_type="entity", entity_id=eid)
    assert audit[0]["action"] == graph_store.ACTION_REJECT
    assert audit[0]["reason"] == "误抽"

    src = graph_store.upsert_entity("kube-system")
    dst = graph_store.upsert_entity("systemd-resolved")
    rid = graph_store.upsert_relation(src, dst, "托管")
    assert graph_store.reject_relation(rid) is True
    assert graph_store.get_relation(rid)["status"] == graph_store.STATUS_REJECTED


def test_update_entity_audits_each_field_and_guards_norm_key_clash(kb):
    eid = graph_store.upsert_entity("nginx.conf", type="concept")
    graph_store.upsert_entity("kube-system")

    assert graph_store.update_entity(eid, name="Nginx 配置", type="config",
                                     aliases=["nginx", "Nginx 配置"]) is True
    entity = graph_store.get_entity(eid)
    assert entity["name"] == "Nginx 配置"
    assert entity["type"] == "config"
    assert entity["aliases"] == ["nginx"]

    actions = graph_store.list_audit(entity_type="entity", entity_id=eid)
    assert [a["action"] for a in actions] == [graph_store.ACTION_UPDATE] * 3

    with pytest.raises(ValueError):
        graph_store.update_entity(eid, name="kube system")
    assert graph_store.update_entity("no-such-entity", name="x") is False


def test_suggest_merges_only_marks_pending(kb):
    strong = graph_store.upsert_entity("nginx.conf", type="config")
    weak = graph_store.upsert_entity("nginx 配置", type="config")
    graph_store.add_mentions(strong, [_mention(strong, surface="nginx.conf")])
    graph_store.add_mentions(strong, [_mention(strong, chunk_id="chunk-g2", surface="nginx.conf")])
    graph_store.add_mentions(
        strong, [_mention(strong, chunk_id="chunk-g2", surface="NGINX.conf", offset=9)]
    )
    graph_store.add_mentions(weak, [_mention(weak, surface="nginx 配置")])
    graph_store.add_mentions(weak, [_mention(weak, chunk_id="chunk-g2", surface="nginx 配置")])

    suggestions = graph_store.suggest_merges()
    # 弱方（mention_count 少的那条）被标待确认，强方保持 active
    assert [(s["src_id"], s["target_id"]) for s in suggestions] == [(weak, strong)]
    assert suggestions[0]["jaccard"] == pytest.approx(1.0)

    weak_row = graph_store.get_entity(weak)
    assert weak_row["status"] == graph_store.STATUS_PENDING
    assert weak_row["merged_into"] == strong
    # 只建议不合并：两行都还在，mentions 一条不少
    assert graph_store.get_entity(strong)["status"] == graph_store.STATUS_ACTIVE
    assert len(graph_store.entity_mentions(weak)) == 2
    assert graph_store.list_audit(entity_type="entity", entity_id=weak)[0]["action"] == (
        graph_store.ACTION_SUGGEST_MERGE
    )


def test_suggest_merges_ignores_different_types(kb):
    a = graph_store.upsert_entity("nginx.conf", type="config")
    b = graph_store.upsert_entity("nginx 配置", type="concept")
    graph_store.add_mentions(a, [_mention(a, surface="nginx.conf")])
    graph_store.add_mentions(b, [_mention(b, surface="nginx 配置")])
    assert graph_store.suggest_merges() == []


# ── 规模闸与图谱读侧 ──


def test_scale_guard_raises_instead_of_dropping(kb, monkeypatch):
    monkeypatch.setattr(graph_store, "MAX_ENTITIES", 1)
    graph_store.upsert_entity("nginx.conf")
    with pytest.raises(graph_store.GraphScaleError):
        graph_store.upsert_entity("kube-system")
    # 已存在实体不受闸门影响（重复抽取不该被规模闸挡住）
    assert graph_store.upsert_entity("nginx.conf")

    monkeypatch.setattr(graph_store, "MAX_ENTITIES", 5000)
    monkeypatch.setattr(graph_store, "MAX_RELATIONS", 1)
    a = graph_store.upsert_entity("a")
    b = graph_store.upsert_entity("b")
    c = graph_store.upsert_entity("c")
    graph_store.upsert_relation(a, b, "依赖")
    with pytest.raises(graph_store.GraphScaleError):
        graph_store.upsert_relation(b, c, "依赖")
    # 同一三元组重复写不算新增，不触闸
    assert graph_store.upsert_relation(a, b, "依赖")


def test_graph_only_returns_entities_from_visible_documents(kb):
    from knowledge import acl

    visible = graph_store.upsert_entity("nginx.conf", type="config")
    hidden = graph_store.upsert_entity("内网主机", type="host")
    graph_store.add_mentions(visible, [_mention(visible, chunk_id="chunk-g1")])
    graph_store.add_mentions(
        hidden, [{"chunk_id": "chunk-b1", "doc_id": DOC_ROLE_B, "surface": "内网主机"}]
    )
    rid = graph_store.upsert_relation(visible, hidden, "部署于")
    graph_store.add_relation_evidence(rid, [{"chunk_id": "chunk-g1", "snippet": "证据"}])

    acl_sql, acl_params = acl.visible_docs_clause(
        ROLE_A, acl.load_role_scope(ROLE_A)
    )
    scoped = graph_store.graph(hops=1, limit=50, acl_sql=acl_sql, acl_params=acl_params)
    assert [e["id"] for e in scoped["entities"]] == [visible]
    # 关系两端都在可见集合里才返回：隐藏实体被 ACL 挡掉，边也就不该出现
    assert scoped["relations"] == []

    acl_sql, acl_params = acl.visible_docs_clause(
        ROLE_B, acl.load_role_scope(ROLE_B)
    )
    wide = graph_store.graph(hops=1, limit=50, acl_sql=acl_sql, acl_params=acl_params)
    assert {e["id"] for e in wide["entities"]} == {visible, hidden}
    assert [r["id"] for r in wide["relations"]] == [rid]
    assert wide["relations"][0]["evidence_count"] == 1


def test_graph_excludes_tombstones(kb):
    eid = graph_store.upsert_entity("nginx.conf")
    graph_store.add_mentions(eid, [_mention(eid)])
    graph_store.reject_entity(eid)
    out = graph_store.graph(hops=1, limit=50)
    assert out == {"entities": [], "relations": []}
