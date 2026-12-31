"""自动重规划预算 P1：环境变量解析/钳制、双阈值（窗口冷却 + 终身硬顶）、手动恢复宽限与 replan_failed。"""
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import replan_service as rs
from agent.harness.contracts import LLMOutput
from config import _env_int, settings

_TS_FMT = "%Y-%m-%d %H:%M:%S"


def _fmt(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime(_TS_FMT)


@pytest.fixture
def budget_db(tmp_workspace, monkeypatch):
    import db as dbpkg
    import db._conn as _conn_mod
    from db import goal_plan_store as gp
    from db import goal_continuation, goal_replan_store as gr

    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "replan-budget.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    gp._reset_memo_for_tests()
    goal_continuation._reset_memo_for_tests()
    gr._reset_memo_for_tests()
    monkeypatch.setattr(settings, "agent_auto_replan_max_per_window", 3, raising=False)
    monkeypatch.setattr(settings, "agent_auto_replan_window_s", 1800, raising=False)
    monkeypatch.setattr(settings, "agent_auto_replan_max_per_goal", 12, raising=False)
    try:
        yield path
    finally:
        dbpkg._close_all_connections()
        if original:
            dbpkg.init_db(original)
        dbpkg._close_all_connections()
        gp._reset_memo_for_tests()
        goal_continuation._reset_memo_for_tests()
        gr._reset_memo_for_tests()


def _backdate_proposals(goal_id: str, created_ts: int, count: int | None = None) -> None:
    import db._conn as _conn_mod
    from db import goal_replan_store as gr
    gr.ensure_tables()
    stamp = _fmt(created_ts)
    conn = _conn_mod._get_conn()
    try:
        if count is None:
            conn.execute("UPDATE goal_replan_proposals SET created_at = ? WHERE goal_id = ?",
                         (stamp, goal_id))
        else:
            rows = conn.execute(
                "SELECT id FROM goal_replan_proposals WHERE goal_id = ? ORDER BY rowid ASC",
                (goal_id,)).fetchall()
            for r in rows[:count]:
                conn.execute("UPDATE goal_replan_proposals SET created_at = ? WHERE id = ?",
                             (stamp, r["id"]))
        conn.commit()
    finally:
        conn.close()


def _insert_proposal(goal_id: str, tag: str) -> dict:
    from db import goal_replan_store as gr
    row = gr.create_proposal(
        goal_id=goal_id, conversation_id="conv-b", old_plan_id=f"old-{tag}",
        new_plan_id=f"new-{tag}", reason="测试提案", diff={}, replan_seq=1)
    assert row is not None
    return row


# ── 配置解析与边界钳制 ──

def test_env_int_and_settings_env_loading(monkeypatch):
    monkeypatch.setenv("TEST_RP_INT_OK", " 7 ")
    assert _env_int("TEST_RP_INT_OK", 3) == 7
    monkeypatch.setenv("TEST_RP_INT_BAD", "abc")
    assert _env_int("TEST_RP_INT_BAD", 3) == 3
    monkeypatch.delenv("TEST_RP_INT_MISSING", raising=False)
    assert _env_int("TEST_RP_INT_MISSING", 9) == 9

    from config import Settings
    monkeypatch.setenv("AGENT_AUTO_REPLAN_MAX_PER_WINDOW", "5")
    monkeypatch.setenv("AGENT_AUTO_REPLAN_WINDOW_S", "3600")
    monkeypatch.setenv("AGENT_AUTO_REPLAN_MAX_PER_GOAL", "20")
    s = Settings()
    assert (s.agent_auto_replan_max_per_window, s.agent_auto_replan_window_s,
            s.agent_auto_replan_max_per_goal) == (5, 3600, 20)

    # 非数字 env 不让 Settings() 启动崩溃，回落默认
    monkeypatch.setenv("AGENT_AUTO_REPLAN_MAX_PER_WINDOW", "not-a-number")
    s2 = Settings()
    assert s2.agent_auto_replan_max_per_window == 3


@pytest.mark.parametrize("w,ws,g,expected", [
    (3, 1800, 12, (3, 1800, 12)),
    (0, 1800, 12, (0, 1800, 12)),          # 0 是合法显式语义：只暂停不提案
    (-2, 1800, 12, (3, 1800, 12)),         # 负数回落默认
    (5, 0, 12, (5, 1800, 12)),             # window_s<=0 回落默认 1800
    (5, -10, 12, (5, 1800, 12)),
    (5, 20, 12, (5, 60, 12)),              # 0<window_s<60 钳到最小 60
    (5, 1800, 0, (5, 1800, 12)),           # max_per_goal<=0 回落默认 12
    ("bad", "bad", "bad", (3, 1800, 12)),  # 非整数类型全部回落默认
])
def test_resolve_budgets_clamping(budget_db, monkeypatch, w, ws, g, expected):
    monkeypatch.setattr(settings, "agent_auto_replan_max_per_window", w)
    monkeypatch.setattr(settings, "agent_auto_replan_window_s", ws)
    monkeypatch.setattr(settings, "agent_auto_replan_max_per_goal", g)
    b = rs.resolve_replan_budgets()
    assert (b["max_per_window"], b["window_s"], b["max_per_goal"]) == expected


def test_window_zero_disables_proposal_even_with_grants(budget_db):
    from db import goal_replan_store as gr
    b = {"max_per_window": 0, "window_s": 1800, "max_per_goal": 12}
    rs.grant_user_resume_quota("g-zero", budgets=b)
    st = rs.budget_status("g-zero", budgets=b)
    assert st["block_reason"] == "replan_budget"
    assert gr.get_grant("g-zero")["bonus"] == 0  # 显式关闭窗口时不因 bonus 变相开启


def test_max_per_goal_smaller_than_window_binds_first(budget_db, caplog):
    monkeypatch_b = {"max_per_window": 5, "window_s": 1800, "max_per_goal": 2}
    for i in range(2):
        _insert_proposal("g-small", str(i))
    st = rs.budget_status("g-small", budgets=monkeypatch_b)
    assert st["block_reason"] == "replan_budget"  # 终身硬顶 2 先于窗口 5 触发
    assert st["used_total"] == 2 and st["used_window"] == 2


# ── 双阈值：窗口冷却 vs 终身硬顶 ──

def test_window_cooldown_expires_after_window_passes(budget_db):
    now_i = int(time.time())
    for i in range(3):
        _insert_proposal("g-win", str(i))
    # 默认窗口 3 / 1800s：刚插入 3 条 -> 窗口满，未达终身 12 -> replan_cooldown
    st = rs.budget_status("g-win", now_ts=now_i)
    assert st["block_reason"] == "replan_cooldown"
    assert (st["used_window"], st["window_limit"], st["used_total"]) == (3, 3, 3)
    assert rs.replan_budget_exhausted("g-win") is True
    assert rs.replan_block_reason("g-win") == "replan_cooldown"

    # 把 3 条历史提案推到 31 分钟前 -> 窗口额度自然恢复，终身计数仍为 3（审计不删）
    _backdate_proposals("g-win", now_i - 1860)
    st2 = rs.budget_status("g-win", now_ts=now_i)
    assert st2["block_reason"] == "" and st2["used_window"] == 0 and st2["used_total"] == 3


def test_lifetime_hard_cap_blocks_even_outside_window(budget_db):
    now_i = int(time.time())
    for i in range(12):
        _insert_proposal("g-life", str(i))
    _backdate_proposals("g-life", now_i - 86400)  # 全部在窗口外
    st = rs.budget_status("g-life", now_ts=now_i)
    assert st["used_window"] == 0
    assert st["block_reason"] == "replan_budget" and st["total_limit"] == 12


def test_manual_grant_resets_window_adds_bonus_and_keeps_same_second_clean(budget_db):
    from db import goal_replan_store as gr
    t0 = 1_800_000_000
    # 终身 12 条全在窗口外 + 恢复当秒恰好有 1 条旧提案
    for i in range(12):
        _insert_proposal("g-grant", str(i))
    _backdate_proposals("g-grant", t0 - 7200)
    # 手动塞一条 created_at 恰好等于 t0 当秒的提案，验证严格大于排除它
    import db._conn as _conn_mod
    gr.ensure_tables()
    conn = _conn_mod._get_conn()
    try:
        conn.execute("UPDATE goal_replan_proposals SET created_at = ? WHERE goal_id = ?",
                     (_fmt(t0), "g-grant"))
        conn.commit()
    finally:
        conn.close()

    grant = gr.record_grant("g-grant", bonus_increment=3, reset_window=True, now_ts=t0)
    assert grant["granted_at"] == t0 and grant["bonus"] == 3
    st = rs.budget_status("g-grant", now_ts=t0)
    # granted_at=t0 晚于窗口起点 t0-1800，采用严格 > 比较：当秒旧提案不占新窗口
    assert st["used_window"] == 0 and st["block_reason"] == ""
    assert st["total_limit"] == 15  # 12 + bonus 3
    assert gr.count_auto_proposals("g-grant") == 12  # 历史审计一条未删


@pytest.mark.asyncio
async def test_resume_route_grants_quota(budget_db):
    from db import goal_continuation, goal_plan_store as gp
    from routes.goal_plan import resume_goal_continuation

    goal = gp.create_goal("conv-gr", "恢复宽限", "完成服务恢复", "")
    goal = gp.revise_goal(goal["goal_id"], goal["version"], {"status": "active"})
    plan = gp.create_plan_with_steps("conv-gr", goal["goal_id"], [{"title": "A", "detail": "a"}])
    gp.approve_plan(plan["plan_id"])
    gc_row = goal_continuation.claim(goal["goal_id"], now=int(time.time()), interval=60)
    goal_continuation.finish(
        goal["goal_id"], expected_attempt=gc_row["attempts"], fingerprint="f",
        progressed=False, next_run_at=int(time.time()) + 60, stop_reason="replan_cooldown")
    for i in range(3):
        _insert_proposal(goal["goal_id"], f"old-{i}")

    assert rs.budget_status(goal["goal_id"])["block_reason"] == "replan_cooldown"
    res = await resume_goal_continuation(goal["goal_id"])
    assert res == {"resumed": True, "goal_id": goal["goal_id"]}
    assert goal_continuation.get(goal["goal_id"])["paused"] == 0
    st = rs.budget_status(goal["goal_id"])
    assert st["block_reason"] == "" and st["used_window"] == 0 and st["window_limit"] == 3


# ── propose_replan 端到端预算行为 ──

def _good_json() -> str:
    return '{"steps":[{"title":"回滚配置","detail":"回滚后检查退出码","target_host":""}]}'


def _seed_goal(cid: str):
    from db import goal_plan_store as gp
    goal = gp.create_goal(cid, "预算验证", "完成服务配置修复", "")
    goal = gp.revise_goal(goal["goal_id"], goal["version"], {"status": "active"})
    steps = [{"title": "检查", "detail": "df -h"}, {"title": "修复", "detail": "重载"}]
    plan = gp.create_plan_with_steps(cid, goal["goal_id"], steps)
    gp.approve_plan(plan["plan_id"])
    return goal, gp.get_active_plan(cid)


class _FakeLLM:
    def __init__(self, content: str = _good_json(), fail: bool = False):
        self.content = content
        self.fail = fail
        self.calls = 0

    async def call(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise TimeoutError("llm timeout")
        return LLMOutput(content=self.content, prompt_tokens=10, completion_tokens=20)


@pytest.mark.asyncio
async def test_propose_replan_custom_window_then_manual_resume_recovers(budget_db, monkeypatch):
    monkeypatch.setattr(settings, "agent_auto_replan_max_per_window", 2)
    monkeypatch.setattr(settings, "agent_auto_replan_window_s", 1800)
    monkeypatch.setattr(settings, "agent_auto_replan_max_per_goal", 5)
    from db import goal_plan_store as gp
    goal, current = _seed_goal("conv-custom-win")
    client = _FakeLLM()

    for _ in range(2):
        prop = await rs.propose_replan("conv-custom-win", goal["goal_id"], current["plan_id"], "t",
                                       model_cfg={"model_id": "m"}, llm_client=client)
        assert prop is not None
        current = gp.approve_plan(prop["new_plan_id"])

    # 窗口配额 2 用完（终身顶 5 还没到）-> 不调 LLM、不产提案
    assert await rs.propose_replan("conv-custom-win", goal["goal_id"], current["plan_id"], "t",
                                   model_cfg={"model_id": "m"}, llm_client=client) is None
    assert client.calls == 2
    assert rs.budget_status(goal["goal_id"])["block_reason"] == "replan_cooldown"

    # 手动恢复授予宽限 -> 窗口重置、bonus +2 -> 可再次提案且恒 awaiting_approval
    rs.grant_user_resume_quota(goal["goal_id"])
    prop3 = await rs.propose_replan("conv-custom-win", goal["goal_id"], current["plan_id"], "t",
                                    model_cfg={"model_id": "m"}, llm_client=client)
    assert prop3 is not None and client.calls == 3
    p3 = gp.get_plan(prop3["new_plan_id"])
    assert p3["status"] == "awaiting_approval" and not p3.get("approved_by")


# ── 引擎集成：replan_cooldown / replan_failed ──

async def _run_engine_stuck_once(monkeypatch, cid: str, goal_id: str):
    from agent import goal_continuation_engine as eng_mod
    from db import goal_continuation
    import routes.agent as ra

    monkeypatch.setattr(ra, "_acquire_global_run_slot", lambda: _aval(True))
    monkeypatch.setattr(ra, "_acquire_run_slot", lambda *_a: _aval(None))
    monkeypatch.setattr(ra, "_release_global_run_slot_sync", lambda: None)
    monkeypatch.setattr(ra, "_release_run_slot_sync", lambda *_a: None)
    monkeypatch.setattr("agent.goal_continuation_engine.run_headless_once", lambda **kw: _aval(
        SimpleNamespace(state="completed", permission_requested=False, content="stuck",
                        error="", cost={}, iterations=1)))
    monkeypatch.setattr(settings, "agent_auto_replan_enabled", True, raising=False)

    goal_continuation.ensure_tables()
    claim = goal_continuation.claim(goal_id, now=1, interval=60)
    goal_continuation.finish(goal_id, expected_attempt=claim["attempts"], fingerprint="init",
                             progressed=False, next_run_at=0)
    cand = [c for c in goal_continuation.list_due(now=10**10, limit=5) if c["goal_id"] == goal_id]
    assert len(cand) == 1
    await eng_mod.GoalContinuationEngine(poll_seconds=60)._execute(cand[0])
    return goal_continuation.get(goal_id)


async def _aval(v):
    return v


@pytest.mark.asyncio
async def test_engine_cooldown_and_llm_failure_states(budget_db, monkeypatch):
    import database as db
    from db import goal_plan_store as gp

    # 场景 1：窗口配额耗尽 -> stop_reason='replan_cooldown'，不调提案 LLM
    cid1 = db.create_conversation(title="冷却", mode="ssh")["id"]
    goal1, _ = _seed_goal(cid1)
    for i in range(3):
        _insert_proposal(goal1["goal_id"], f"c{i}")
    called = []
    orig_client = rs.StreamLLMClient
    monkeypatch.setattr(rs, "StreamLLMClient",
                        lambda **kw: called.append(1) or _FakeLLM())
    row1 = await _run_engine_stuck_once(monkeypatch, cid1, goal1["goal_id"])
    assert row1["paused"] == 1 and row1["stop_reason"] == "replan_cooldown"
    assert called == []  # 冷却阻断时连提案 LLM 都不调
    monkeypatch.setattr(rs, "StreamLLMClient", orig_client)

    # 场景 2：预算充足但提案 LLM 超时/坏 JSON -> stop_reason='replan_failed'，原计划不被 supersede
    cid2 = db.create_conversation(title="失败", mode="ssh")["id"]
    goal2, old_plan2 = _seed_goal(cid2)
    monkeypatch.setattr("agent.headless_run.resolve_model",
                        lambda: {"model_id": "m", "base_url": "http://127.0.0.1:9", "api_key": "x"})
    monkeypatch.setattr(rs, "StreamLLMClient", lambda **kw: _FakeLLM(content="这不是JSON"))
    row2 = await _run_engine_stuck_once(monkeypatch, cid2, goal2["goal_id"])
    assert row2["paused"] == 1 and row2["stop_reason"] == "replan_failed"
    assert gp.get_active_plan(cid2)["plan_id"] == old_plan2["plan_id"]
    assert gp.get_active_plan(cid2)["status"] == "approved"

    # 场景 3：提案 LLM 抛超时异常 -> 同样落 replan_failed 且 goal 保持暂停
    cid3 = db.create_conversation(title="超时", mode="ssh")["id"]
    goal3, _ = _seed_goal(cid3)
    monkeypatch.setattr(rs, "StreamLLMClient", lambda **kw: _FakeLLM(fail=True))
    row3 = await _run_engine_stuck_once(monkeypatch, cid3, goal3["goal_id"])
    assert row3["paused"] == 1 and row3["stop_reason"] == "replan_failed"


def test_replan_service_source_has_no_auto_approve():
    """铁律源码守卫：预算可调后，replan_service 依然不含任何自动批准入口。"""
    src = Path(rs.__file__).read_text(encoding="utf-8")
    assert "approve_plan(" not in src and "adjudicate_goal(" not in src
