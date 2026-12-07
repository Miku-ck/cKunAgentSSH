"""用户画像学习的调度接线（`knowledge/worker.py` 的 profile job）。

守一件曾真实漏掉的事：`style_learner.ingest()` / `decay()` 在生产代码里**零调用**
—— 路由只暴露了 `list_profile` / `update_item`（读与人工改），学习通路不存在，
`kb_user_profile` 永远是空表。`ingest` 按游标扫 `messages` + `bot_messages`，
没有调度就等于画像功能没上线。

钉住五件事：
1. 首次跑会入队并真的学到东西（不是空转）；
2. 间隔内不重复入队（水位生效），已有 pending 时也不重复投；
3. 游标语义：同一批消息不会被反复当新证据（防 score 虚高）；
4. 调度自身失败不拖垮消费循环；
5. job 走 worker 既有的失败退避，不另起常驻循环。
"""
from __future__ import annotations

import asyncio

import pytest

import database as db
from knowledge import store, style_learner, worker


@pytest.fixture
def kb(db_file):
    store.reset_flags()
    yield db_file
    store.reset_flags()


def _seed_user_messages(texts: "list[str]") -> None:
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) "
            "VALUES ('c1', 't', datetime('now'), datetime('now'))"
        )
        for i, text in enumerate(texts):
            conn.execute(
                "INSERT INTO messages (id, conversation_id, role, content, created_at) "
                "VALUES (?, 'c1', 'user', ?, datetime('now'))",
                (f"m{i}", text),
            )
        conn.commit()
    finally:
        conn.close()


def _profile_jobs() -> "list[str]":
    return [j["kind"] for j in store.next_jobs(50) if j["kind"] == worker.JOB_PROFILE]


# ── 1. 真的学到东西 ─────────────────────────────────────────────────────────


def test_first_run_enqueues_and_learns(kb):
    _seed_user_messages(["以后都别再啰嗦了", "我喜欢简洁的回答"])
    assert worker._maybe_enqueue_profile() is True
    assert _profile_jobs() == [worker.JOB_PROFILE]

    result = asyncio.run(worker.KBWorker().run_once())
    assert result["done"] == 1

    keys = {item["key"] for item in style_learner.list_profile(limit=50)}
    assert any(k.startswith("pref:") for k in keys), "偏好没学到"
    assert any(k.startswith("style:") for k in keys), "风格档位没学到"


def test_profile_job_registered_in_handlers(kb):
    """处理器必须在注册表里，否则 job 会被当「不认识」跳过并永久留在队列。"""
    assert worker.JOB_PROFILE in worker._handlers


def test_handler_marks_watermark(kb):
    _seed_user_messages(["帮我看看 nginx 配置"])
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())
    assert worker._profile_last_run(), "跑完没写水位，下一轮会立刻重复入队"


# ── 2. 不重复入队 ───────────────────────────────────────────────────────────


def test_no_re_enqueue_within_interval(kb):
    _seed_user_messages(["以后都简洁点"])
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())
    assert worker._maybe_enqueue_profile() is False, "间隔内不该再投"


def test_no_duplicate_when_one_is_already_pending(kb):
    assert worker._maybe_enqueue_profile() is True
    assert worker._maybe_enqueue_profile() is False, "已有 pending 时重复投会堆队列"


def test_re_enqueue_after_interval_elapsed(kb):
    _seed_user_messages(["以后都简洁点"])
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES (?,?,?)",
            (worker._PROFILE_LAST_KEY, "2000-01-01 00:00:00", "2000-01-01 00:00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    assert worker._maybe_enqueue_profile() is True


def test_corrupt_watermark_does_not_wedge_scheduling(kb):
    """脏水位不该让调度永久卡住：解析失败按「该跑了」处理。"""
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES (?,?,?)",
            (worker._PROFILE_LAST_KEY, "不是时间", "2000-01-01 00:00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    assert worker._maybe_enqueue_profile() is True


# ── 3. 游标语义：同批消息不重复计证据 ───────────────────────────────────────


def test_same_messages_are_not_counted_twice(kb):
    """游标不写回去，score 会单调虚高 —— 防漂移就废了。"""
    _seed_user_messages(["以后都别再啰嗦了"])
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())
    before = {i["key"]: i["evidence_count"] for i in style_learner.list_profile(limit=50)}

    # 水位拨回过去强制重跑：游标已推进，同一批消息不该再算新证据
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES (?,?,?)",
            (worker._PROFILE_LAST_KEY, "2000-01-01 00:00:00", "2000-01-01 00:00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())
    after = {i["key"]: i["evidence_count"] for i in style_learner.list_profile(limit=50)}
    assert after == before


def test_new_messages_after_cursor_are_learned(kb):
    _seed_user_messages(["以后都别再啰嗦了"])
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())

    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, created_at) "
            "VALUES ('m-new', 'c1', 'user', '我喜欢表格形式的输出', datetime('now', '+1 second'))"
        )
        conn.commit()
    finally:
        conn.close()

    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value, updated_at) VALUES (?,?,?)",
            (worker._PROFILE_LAST_KEY, "2000-01-01 00:00:00", "2000-01-01 00:00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())

    values = {i["value"] for i in style_learner.list_profile(limit=50)}
    assert any("表格" in v for v in values), "游标之后的新消息没学到"


# ── 4. 调度失败不拖垮消费循环 ───────────────────────────────────────────────


def test_scheduler_failure_does_not_kill_the_tick(kb, monkeypatch):
    def _boom():
        raise RuntimeError("调度炸了")

    monkeypatch.setattr(worker, "_maybe_enqueue_profile", _boom)
    result = asyncio.run(worker.KBWorker().run_once())
    assert result == {"done": 0, "failed": 0, "skipped": 0}


# ── 5. 画像与知识库主链路互不干扰 ───────────────────────────────────────────


def test_profile_job_failure_goes_through_normal_backoff(kb, monkeypatch):
    """处理器抛错走 store.fail_job（attempts+1 + 退避），不静默吞掉。"""
    monkeypatch.setattr(
        worker._style, "ingest", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("画像炸了"))
    )
    worker._maybe_enqueue_profile()
    result = asyncio.run(worker.KBWorker().run_once())
    assert result["failed"] == 1
    jobs = store.list_jobs(limit=50)
    (job,) = [j for j in jobs if j["kind"] == worker.JOB_PROFILE]
    assert job["attempts"] == 1
    assert "画像炸了" in (job["last_error"] or "")


def test_learning_never_writes_memories(kb):
    """知识域铁律：画像学习绝不写 memories（那边有不限 scope 的淘汰 SQL）。"""
    _seed_user_messages(["以后都别再啰嗦了"])
    worker._maybe_enqueue_profile()
    asyncio.run(worker.KBWorker().run_once())
    conn = db._get_conn()
    try:
        n = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    finally:
        conn.close()
    assert n == 0
