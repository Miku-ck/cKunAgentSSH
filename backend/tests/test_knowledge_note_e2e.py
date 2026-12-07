"""一篇真实笔记的端到端链路：录入 → 分块 → 图谱抽取 → 三路检索。

守的是「链路拼起来真的能用」，各环节的单测（分块确定性、抽取预算、种子匹配、
RRF 融合）都钉过，但只有这篇测试能抓到环节之间接缝上的断裂 —— 例如抽取端
放宽了标识符正则而检索端没跟上（断点 2 的真实成因）。

LLM 调用点（`graph_extract._call_llm`）用桩替换：桩按批返回「候选全收」的合法
payload，不测模型本身，只测桩之后的落库与检索是否真实工作。向量路依赖外部
embedding 服务，这里必然为空 —— 三路检索退化为 FTS + 图扩展，这正是无模型
环境下的真实降级形态，断言按此口径写。
"""
from __future__ import annotations

import asyncio
import json

import pytest

import database as db
from db.knowledge_schema import init_knowledge_schema
from knowledge import graph_extract, ingest, retrieve, store
from knowledge import graph_store

# 一篇真实的运维笔记：实体重复出现（过频次剪枝），含带点/连字符标识符与中文实体
# —— 正是种子匹配修复针对的两类。每个实体至少出现 3 次，保证候选能活下来。
NOTE_TITLE = "抛丸机产线 nginx 部署笔记"
NOTE_TEXT = """\
# 抛丸机产线 nginx 部署笔记

nginx.conf 是网关的核心配置文件。每次修改 nginx.conf 之后，必须重启 nginx
服务才能生效：systemctl restart nginx。nginx 跑在 kube-system 命名空间里，
kube-system 里同时还部署了 coredns 与 metrics-server。

抛丸机的变频器通过 PLC 控制转速：PLC 读取变频器的状态字，再经 modbus 总线
下发转速指令。变频器报警码 E03 表示过流，处理办法是先检查变频器的散热风扇，
再检查 PLC 侧的输出电流上限参数。
"""


@pytest.fixture
def kb(db_file):
    """真实 SQLite + 知识库表 + FTS 可用性缓存复位（切库后必须重探）。"""
    conn = db._get_conn()
    init_knowledge_schema(conn)
    conn.commit()
    conn.close()
    store.reset_flags()
    return db_file


def _stub_llm(monkeypatch):
    """把 LLM 调用点换成「候选全收」的合法桩：记录批次，按批构造 payload。

    桩不猜候选 —— `_build_batches` 的返回值被截获，canonical 直接取
    `Cand.text`（候选代表面），类型统一 config；关系取批内 co-occur 对，
    evidence_idx 恒 0（批内必有切片）。这正是契约允许的最小合法输出。
    """
    batches: "list[graph_extract.Batch]" = []
    orig_build = graph_extract._build_batches

    def spy(cset):
        result = orig_build(cset)
        batches.extend(result)
        return result

    monkeypatch.setattr(graph_extract, "_build_batches", spy)
    calls = {"n": 0}

    async def fake_llm(block: str, model_cfg: dict) -> str:
        batch = batches[calls["n"]]
        calls["n"] += 1
        idx_by_text = {c.text: i for i, c in enumerate(batch.entities)}
        payload = {
            "entities": [
                {"idx": i, "canonical": c.text, "type": graph_store.ENTITY_TYPES[i % len(graph_store.ENTITY_TYPES)],
                 "aliases": [], "drop": False}
                for i, c in enumerate(batch.entities)
            ],
            "relations": [
                {"src": idx_by_text[p.a], "dst": idx_by_text[p.b], "type": "关联",
                 "confidence": 0.8, "evidence_idx": 0}
                for p in batch.pairs
                if p.a in idx_by_text and p.b in idx_by_text
            ],
        }
        return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(graph_extract, "_call_llm", fake_llm)
    return batches


# ── 1. 录入 → 分块 ───────────────────────────────────────────────────────────


def test_note_ingest_chunks_and_enqueues_extract(kb):
    doc = asyncio.run(ingest.ingest_manual(title=NOTE_TITLE, content=NOTE_TEXT))
    doc_id = doc["id"]
    conn = db._get_conn()
    chunks = conn.execute(
        "SELECT COUNT(*) FROM kb_chunks WHERE doc_id = ?", (doc_id,)
    ).fetchone()[0]
    conn.close()
    assert chunks > 0
    assert doc["status"] == "ready"
    # 分块完成即投 extract job —— 图谱抽取的唯一入口（断点：这条链曾没人消费）
    kinds = [j["kind"] for j in store.next_jobs(50)]
    assert "extract" in kinds


# ── 2. 抽取 → 图谱落库 ───────────────────────────────────────────────────────


def test_note_extraction_fills_graph(kb, monkeypatch):
    res = asyncio.run(ingest.ingest_manual(title=NOTE_TITLE, content=NOTE_TEXT))
    doc_id = res["id"]
    _stub_llm(monkeypatch)

    result = asyncio.run(
        graph_extract.extract_document(doc_id, model_cfg={"id": "stub", "max_tokens": 1024})
    )
    assert result["skipped"] == ""
    assert result["batches_run"] > 0
    assert result["entities"] > 0
    assert result["mentions"] > 0

    conn = db._get_conn()
    ents = conn.execute(
        "SELECT name, status FROM kb_entities WHERE status = 'active'"
    ).fetchall()
    assert ents, "抽取后图谱里必须有活跃实体"
    assert conn.execute(
        "SELECT COUNT(*) FROM kb_mentions"
    ).fetchone()[0] > 0


# ── 3. 三路检索：FTS 直命中 + 图扩展经邻居找回 ────────────────────────────────


def _extract_then_search(kb, monkeypatch, query: str):
    doc = asyncio.run(ingest.ingest_manual(title=NOTE_TITLE, content=NOTE_TEXT))
    _stub_llm(monkeypatch)
    asyncio.run(
        graph_extract.extract_document(doc["id"], model_cfg={"id": "stub"})
    )
    return asyncio.run(retrieve.search(query, role_id="", top_k=8)), doc["id"]


def test_note_retrievable_by_entity_name_via_fts(kb, monkeypatch):
    hits, doc_id = _extract_then_search(kb, monkeypatch, "nginx 重启")
    assert hits, "按实体名检索必须能找回笔记"
    assert all(h.doc_id == doc_id for h in hits)
    assert any(h.via == "fts" for h in hits)


def test_alias_query_reaches_chunks_through_graph_path(kb, monkeypatch):
    """别名检索必须走图扩展路命中。

    正文里没有别名字样（'测试别名'），FTS 天然零命中 —— 唯一可能命中的通路是
    种子匹配的别名 LIKE（断点 2 修复的宽松档）→ 关系一跳 → 邻域切片。这是
    「图扩展在真实链路上确实工作」的最强证据：融合与截尾都不会偶然送出命中。
    """
    doc = asyncio.run(ingest.ingest_manual(title=NOTE_TITLE, content=NOTE_TEXT))
    batches = _stub_llm(monkeypatch)

    async def alias_llm(block: str, model_cfg: dict) -> str:
        batch = batches[0]
        payload = {
            "entities": [
                {"idx": 0, "canonical": batch.entities[0].text,
                 "type": graph_store.ENTITY_TYPES[0], "aliases": ["测试别名"], "drop": False},
                *[{"idx": i, "canonical": c.text, "type": graph_store.ENTITY_TYPES[i % len(graph_store.ENTITY_TYPES)],
                   "aliases": [], "drop": False}
                  for i, c in enumerate(batch.entities) if i > 0],
            ],
            "relations": [
                {"src": 0, "dst": 1, "type": "关联", "confidence": 0.8, "evidence_idx": 0},
            ],
        }
        return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(graph_extract, "_call_llm", alias_llm)
    result = asyncio.run(
        graph_extract.extract_document(doc["id"], model_cfg={"id": "stub"})
    )
    assert result["entities"] > 0, "笔记里必须至少抽出一个实体"
    assert len(batches[0].entities) >= 2, "别名测试需要批内至少两个候选才能建关系"

    hits = asyncio.run(retrieve.search("测试别名", role_id="", top_k=8))
    assert hits, "别名检索必须能命中实体所在的切片（经图扩展路）"
    assert any(h.via.startswith("graph:") for h in hits), \
        "正文没有别名字样，命中只能来自图扩展；via 里没有 graph:* 说明图路断了"


# ── 4. 图谱语义层：别名 / 视角在实体详情上可见 ────────────────────────────────


def test_entity_detail_exposes_perspective_after_set(kb, monkeypatch):
    """「角色 ↔ 图谱」的连接点（断点 3）：视角写入后实体详情必须能看到。"""
    doc = asyncio.run(ingest.ingest_manual(title=NOTE_TITLE, content=NOTE_TEXT))
    _stub_llm(monkeypatch)
    asyncio.run(
        graph_extract.extract_document(doc["id"], model_cfg={"id": "stub"})
    )
    conn = db._get_conn()
    conn.execute(
        "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES ('role-ops', '运维', 'all')"
    )
    conn.commit()
    conn.close()

    from knowledge import roles

    ent = graph_store.list_entities(limit=1)[0]
    roles.set_perspective(ent["id"], "role-ops", stance="nginx.conf 改完必须重启", weight=2.0)

    views = roles.list_perspectives(ent["id"])
    assert any(p["role_id"] == "role-ops" for p in views), \
        "视角写入后必须出现在实体详情里，不能永远「还没有角色表达过观点」"
