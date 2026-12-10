"""用户风格画像：确定性增量更新 + 防漂移硬规则。

守五件事：
1. 增量更新可单测 —— 同输入同输出（全程 0 次 LLM），score 只在有新证据时上升；
2. pinned 项不被覆盖、不衰减；
3. 30 天无新证据按 0.05/月 下降，地板 0.2 且不淘汰；
4. 总量上限 200 条（满了淘汰分最低的非 pinned；全是 pinned 就拒收新证据）；
5. 每次变更写 kb_audit。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from knowledge import style_learner as sl

NOW = "2026-12-06 12:00:00"

TEXTS = [
    "以后都用中文回答我，别再给我整英文了。",
    "以后都用中文回答我，别再给我整英文了。",
    "我喜欢简短的回答，巡检报告给我两行就够。",
]


def _ago(days: int) -> str:
    base = datetime.strptime(NOW, "%Y-%m-%d %H:%M:%S")
    return (base - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def kb(base_db):
    """base_db 已由 database.init_db 建齐 kb_* 表；这里只给一个可写的连接。"""
    from db._conn import _get_conn

    conn = _get_conn()
    try:
        yield conn
    finally:
        conn.close()


def _insert(conn, item_id, key, *, kind="lexicon", score=0.8, pinned=0, last_seen=NOW):
    conn.execute(
        "INSERT INTO kb_user_profile (id, kind, key, value, score, evidence_count, pinned, "
        "first_seen, last_seen, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (item_id, kind, key, key, score, 3, pinned, last_seen, last_seen, last_seen),
    )
    conn.commit()


def _count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM kb_user_profile").fetchone()[0]


def _snapshot():
    return {r["key"]: (r["value"], r["score"], r["evidence_count"]) for r in sl.list_profile(limit=500)}


# ── 增量更新 ──


def test_observe_creates_items_and_bumps_on_new_evidence(kb):
    summary = sl.observe(TEXTS, now=NOW)
    assert summary["messages"] == len(TEXTS)
    assert summary["applied"] > 0

    rows = sl.list_profile(limit=500)
    kinds = {r["kind"] for r in rows}
    assert {"lexicon", "preference", "style"} <= kinds
    assert any(r["key"].startswith("pref:") for r in rows)

    first = next(r for r in rows if r["key"].startswith("pref:"))
    sl.observe(TEXTS, now=NOW)
    second = sl.get_item(first["id"])
    assert second["score"] > first["score"]
    assert second["evidence_count"] > first["evidence_count"]


def test_observe_is_deterministic(kb):
    sl.observe(TEXTS, now=NOW)
    first = {r["key"]: r["value"] for r in sl.list_profile(limit=500)}
    sl.observe(TEXTS, now=NOW)
    second = {r["key"]: r["value"] for r in sl.list_profile(limit=500)}
    assert first == second


def test_observe_redacts_credentials_before_storing(kb):
    """画像会原样留下偏好原句与词项 —— 凭据 / 私钥 / 带口令的 URL 不能因此长期存着。"""
    sl.observe([
        "以后都用 password=hunter2 这个口令连数据库。",
        "我喜欢连 https://ops:s3cret@example.com/panel 看面板。",
    ], now=NOW)

    blob = json.dumps(sl.list_profile(limit=500), ensure_ascii=False)
    assert "hunter2" not in blob
    assert "s3cret" not in blob
    assert "***" in blob


def test_no_new_evidence_never_raises_score(kb):
    sl.observe(TEXTS, now=NOW)
    before = _snapshot()

    assert sl.observe([], now=NOW)["applied"] == 0
    # Agent 侧合成 user 消息不是用户说的话，计进画像会把系统口吻学成用户口吻
    assert sl.observe(["[系统] 自动接续已批准目标计划。"], now=NOW)["applied"] == 0
    sl.decay(now=NOW)

    assert _snapshot() == before


def test_domain_dimension_hits_entities(kb):
    kb.execute(
        "INSERT INTO kb_entities (id, name, norm_key, aliases, status, mention_count) "
        "VALUES (?,?,?,?,?,?)",
        ("ke-1", "巡检报告", "巡检报告", json.dumps(["巡检"]), "active", 5),
    )
    kb.execute(
        "INSERT INTO kb_entities (id, name, norm_key, aliases, status, mention_count) "
        "VALUES (?,?,?,?,?,?)",
        ("ke-2", "灰度发布", "灰度发布", "[]", "active", 5),
    )
    kb.commit()

    sl.observe(["巡检报告给我两行就够，巡检报告别写太长"], now=NOW)
    keys = {r["key"] for r in sl.list_profile(limit=500)}
    assert "domain:巡检报告" in keys
    assert "domain:灰度发布" not in keys


def test_ingest_counts_each_message_once(kb):
    kb.execute("INSERT INTO conversations (id, title, mode) VALUES (?,?,?)", ("cv-1", "t", "ssh"))
    kb.execute(
        "INSERT INTO messages (id, conversation_id, role, content, created_at) VALUES (?,?,?,?,?)",
        ("m-1", "cv-1", "user", "以后都用中文回答我，别再给我整英文了。", "2026-12-05 10:00:00"),
    )
    kb.execute(
        "INSERT INTO messages (id, conversation_id, role, content, created_at) VALUES (?,?,?,?,?)",
        ("m-2", "cv-1", "assistant", "好的。", "2026-12-05 10:00:01"),
    )
    kb.execute(
        "INSERT INTO bot_conversations (id, title, persona_snapshot, channel) VALUES (?,?,?,?)",
        ("bc-1", "t", "{}", "local"),
    )
    kb.execute(
        "INSERT INTO bot_messages (id, conversation_id, role, content, created_at) "
        "VALUES (?,?,?,?,?)",
        ("bm-1", "bc-1", "user", "我喜欢简短的回答。", "2026-12-05 11:00:00"),
    )
    kb.commit()

    first = sl.ingest(now=NOW)
    assert first["collected"] == 2
    assert first["applied"] > 0
    before = _snapshot()

    second = sl.ingest(now=NOW)
    assert second["collected"] == 0
    assert second["applied"] == 0
    assert _snapshot() == before


# ── 防漂移 ──


def test_pinned_item_is_never_overwritten(kb):
    sl.observe(TEXTS, now=NOW)
    item = next(r for r in sl.list_profile(limit=500) if r["key"].startswith("pref:"))
    pinned = sl.update_item(item["id"], value="用户钉死的写法", pinned=1)
    assert pinned["pinned"] == 1

    sl.observe(TEXTS, now=NOW)
    sl.decay(now="2027-06-01 00:00:00")

    after = sl.get_item(item["id"])
    assert after["value"] == "用户钉死的写法"
    assert after["score"] == pinned["score"]
    assert after["evidence_count"] == pinned["evidence_count"]
    assert after["pinned"] == 1


def test_decay_drops_005_per_month_and_stops_at_floor(kb):
    _insert(kb, "kp-30", "lexicon:term:甲", score=0.8, last_seen=_ago(30))
    _insert(kb, "kp-60", "lexicon:term:乙", score=0.8, last_seen=_ago(60))
    _insert(kb, "kp-90", "lexicon:term:丙", score=0.8, last_seen=_ago(90))
    _insert(kb, "kp-29", "lexicon:term:丁", score=0.8, last_seen=_ago(29))
    _insert(kb, "kp-floor", "lexicon:term:戊", score=0.2, last_seen=_ago(400))
    _insert(kb, "kp-low", "lexicon:term:己", score=0.25, last_seen=_ago(400))
    _insert(kb, "kp-pin", "lexicon:term:庚", score=0.9, pinned=1, last_seen=_ago(400))

    assert sl.decay(now=NOW) == 4

    assert sl.get_item("kp-30")["score"] == pytest.approx(0.75)
    assert sl.get_item("kp-60")["score"] == pytest.approx(0.70)
    assert sl.get_item("kp-90")["score"] == pytest.approx(0.65)
    assert sl.get_item("kp-29")["score"] == pytest.approx(0.80)
    assert sl.get_item("kp-floor")["score"] == pytest.approx(0.20)
    assert sl.get_item("kp-low")["score"] == pytest.approx(0.20)  # 地板，不淘汰
    assert sl.get_item("kp-pin")["score"] == pytest.approx(0.90)
    assert _count(kb) == 7


def test_profile_total_cap_is_200(kb):
    for i in range(199):
        _insert(kb, f"kp-hi-{i:03d}", f"lexicon:term:hi{i}", score=0.9)
    _insert(kb, "kp-low", "lexicon:term:low", score=0.21)
    assert _count(kb) == 200

    summary = sl.observe(TEXTS, now=NOW)
    assert summary["applied"] > 0
    assert _count(kb) == 200
    # 分最低的非 pinned 先出局；本批新项受保护，不会被同批下一条证据挤掉
    assert sl.get_item("kp-low") is None
    assert any(r["key"].startswith("pref:") for r in sl.list_profile(limit=500))


def test_all_pinned_refuses_new_evidence(kb):
    for i in range(200):
        _insert(kb, f"kp-pin-{i:03d}", f"lexicon:term:pin{i}", score=0.9, pinned=1)

    summary = sl.observe(TEXTS, now=NOW)
    assert summary["applied"] == 0
    assert summary["skipped"] > 0
    assert _count(kb) == 200


def test_update_item_edits_value_and_pinned(kb):
    sl.observe(TEXTS, now=NOW)
    item = sl.list_profile(limit=500)[0]

    updated = sl.update_item(item["id"], value="手动改写", pinned=1)
    assert updated["value"] == "手动改写"
    assert updated["pinned"] == 1
    assert sl.update_item("kp-not-exist", value="x") is None


# ── 审计 ──


def test_every_change_writes_audit(kb):
    sl.observe(TEXTS, now=NOW)
    item = sl.list_profile(limit=500)[0]
    sl.update_item(item["id"], value="手动改写", pinned=1)
    _insert(kb, "kp-old", "lexicon:term:旧", score=0.8, last_seen=_ago(60))
    sl.decay(now=NOW)

    rows = kb.execute(
        "SELECT action, actor, entity_id FROM kb_audit WHERE entity_type = 'user_profile'"
    ).fetchall()
    actions = {r["action"] for r in rows}
    assert {"ADD", "EDIT", "DECAY"} <= actions
    assert all(r["actor"] for r in rows)
    assert any(r["entity_id"] == "kp-old" for r in rows)
