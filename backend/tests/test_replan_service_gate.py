"""自动重规划提案安全门 — 恒 awaiting_approval、不自动批准、预算上限、主机范围与并发守卫。"""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import replan_service as rs
from agent.goal_continuation_engine import auto_replan_trigger_reason
from agent.harness.contracts import LLMOutput


@pytest.fixture
def replan_db(tmp_workspace):
    import db as dbpkg
    import db._conn as _conn_mod
    from db import goal_plan_store as gp
    from db import goal_continuation, goal_replan_store as gr

    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "replan-gate.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    gp._reset_memo_for_tests()
    goal_continuation._reset_memo_for_tests()
    gr._reset_memo_for_tests()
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


def _seed_active_goal(cid="conv-rp", hosts=""):
    from db import goal_plan_store as gp
    goal = gp.create_goal(cid, "扩容验证", f"完成服务扩容并验证 {hosts}".strip(),
                          "现有主机 " + hosts if hosts else "")
    assert goal is not None
    goal = gp.revise_goal(goal["goal_id"], goal["version"], {"status": "active"})
    assert goal is not None
    steps = [
        {"title": "检查磁盘", "detail": f"df -h 确认容量 {hosts}".strip()},
        {"title": "重启扩容", "detail": "执行扩容命令并检查退出码"},
    ]
    plan = gp.create_plan_with_steps(cid, goal["goal_id"], steps)
    assert plan is not None
    gp.approve_plan(plan["plan_id"])
    return goal, gp.get_plan(plan["plan_id"]), gp.get_steps(plan["plan_id"])


class FakeLLM:
    def __init__(self, content: str = "", delay: float = 0.0, on_call=None):
        self.content = content
        self.delay = delay
        self.on_call = on_call
        self.calls = 0

    async def call(self, **kwargs):
        self.calls += 1
        if self.on_call is not None:
            self.on_call()
        if self.delay:
            await asyncio.sleep(self.delay)
        return LLMOutput(content=self.content, prompt_tokens=10, completion_tokens=20)


def _good_json():
    return '{"steps":[{"title":"检查磁盘","detail":"df -h"},{"title":"扩容卷","detail":"lvextend 后验证 df -h"}]}'


def test_diff_plans_and_trigger_matrix():
    old = [{"title": "A", "detail": "host=10.0.0.1"}, {"title": "B", "detail": ""}]
    new = [{"title": "A", "detail": "host=10.0.0.1"}, {"title": "C", "detail": "host=10.0.0.2"}]
    d = rs.diff_plans(old, new)
    assert d["added"] == [] and d["removed"] == []
    assert d["modified"] == [{"old": "B", "new": "C"}]
    pure_add = rs.diff_plans(old, [*old, {"title": "新增巡检", "detail": ""}])
    assert pure_add["added"] == ["新增巡检"] and pure_add["removed"] == []
    # B -> C 为 replace（计入 modified 不计 added/removed），10.0.0.2 为新增主机
    assert d["host_scope_expanded"] is True and "10.0.0.2" in d["unexpected_hosts"]

    base_snap = {"plan": {"status": "active"}, "steps": [{"status": "in_progress"}]}
    assert auto_replan_trigger_reason(base_snap, progressed=False, prev_no_progress=0, stop_reason="", enabled=True) == ""
    r2 = auto_replan_trigger_reason(base_snap, progressed=False, prev_no_progress=1, stop_reason="", enabled=True)
    assert "连续" in r2
    blocked_snap = {"plan": {"status": "active"}, "steps": [{"status": "blocked"}]}
    assert "受阻" in auto_replan_trigger_reason(blocked_snap, progressed=False, prev_no_progress=0, stop_reason="", enabled=True)
    # 批准/权限等待/已完成步骤/开关关闭/有进展 一律不触发
    assert auto_replan_trigger_reason(base_snap, progressed=True, prev_no_progress=2, stop_reason="", enabled=True) == ""
    assert auto_replan_trigger_reason(base_snap, progressed=False, prev_no_progress=3, stop_reason="permission", enabled=True) == ""
    assert auto_replan_trigger_reason({"steps": [{"status": "completed"}]}, progressed=False, prev_no_progress=5, stop_reason="", enabled=True) == ""
    assert auto_replan_trigger_reason(base_snap, progressed=False, prev_no_progress=5, stop_reason="", enabled=False) == ""


@pytest.mark.asyncio
async def test_propose_replan_creates_awaiting_only_and_user_approval_resumes(replan_db):
    from db import goal_continuation, goal_plan_store as gp

    goal, old_plan, _ = _seed_active_goal()
    assert goal_continuation.claim(goal["goal_id"], now=1, interval=60) is not None
    goal_continuation.finish(goal["goal_id"], expected_attempt=1, fingerprint="x",
                             progressed=False, next_run_at=999, stop_reason="awaiting_replan_approval")
    assert goal_continuation.get(goal["goal_id"])["paused"] == 1
    assert goal_continuation.list_due(now=999999, limit=10) == []

    client = FakeLLM(_good_json())
    prop = await rs.propose_replan(
        "conv-rp", goal["goal_id"], old_plan["plan_id"], "测试触发",
        model_cfg={"model_id": "m"}, llm_client=client,
    )
    assert prop is not None
    new_plan = gp.get_plan(prop["new_plan_id"])
    assert new_plan["status"] == "awaiting_approval" and new_plan["approved_by"] == ""
    assert gp.get_plan(old_plan["plan_id"])["status"] == "superseded"
    # 未经用户批准：持续推进仍暂停、list_due 仍为空、强制只读计划档仍生效
    assert goal_continuation.list_due(now=999999, limit=10) == []
    from routes._goal_plan_setup import load_goal_plan_state
    assert load_goal_plan_state("conv-rp")["force_plan"] is True

    # 路由快照附带提案 diff
    from routes.goal_plan import get_goal_plan_state
    snap = await get_goal_plan_state(conversation_id="conv-rp")
    assert snap["plan"]["plan_id"] == new_plan["plan_id"]
    assert snap["replan_proposal"] is not None
    assert snap["replan_proposal"]["new_plan_id"] == new_plan["plan_id"]
    assert "diff" in snap["replan_proposal"]

    # 用户批准 -> approved_by='user'，resume 后恢复可推进
    approved = gp.approve_plan(new_plan["plan_id"])
    assert approved is not None and approved["approved_by"] == "user"
    goal_continuation.resume(goal["goal_id"])
    assert goal_continuation.get(goal["goal_id"])["paused"] == 0
    assert load_goal_plan_state("conv-rp")["force_plan"] is False


@pytest.mark.asyncio
async def test_propose_replan_llm_failure_keeps_old_plan(replan_db, monkeypatch):
    goal, old_plan, _ = _seed_active_goal("conv-bad")

    bad = FakeLLM("抱歉，我无法给出计划")
    assert await rs.propose_replan("conv-bad", goal["goal_id"], old_plan["plan_id"], "t",
                                  model_cfg={"model_id": "m"}, llm_client=bad) is None
    assert gp_status(old_plan["plan_id"]) == "approved"

    slow = FakeLLM(_good_json(), delay=0.2)
    monkeypatch.setattr(rs, "LLM_TIMEOUT_S", 0.05)
    assert await rs.propose_replan("conv-bad", goal["goal_id"], old_plan["plan_id"], "t",
                                  model_cfg={"model_id": "m"}, llm_client=slow) is None
    assert gp_status(old_plan["plan_id"]) == "approved"


def gp_status(plan_id: str) -> str:
    from db import goal_plan_store as gp
    p = gp.get_plan(plan_id)
    return str(p["status"]) if p else ""


@pytest.mark.asyncio
async def test_propose_replan_rejects_host_expansion_and_concurrent_change(replan_db):
    goal, old_plan, _ = _seed_active_goal("conv-host", "10.0.0.1")
    out_of_scope = '{"steps":[{"title":"在 10.0.0.99 上改配置","detail":"ssh host=10.0.0.99","target_host":"10.0.0.99"}]}'
    client = FakeLLM(out_of_scope)
    assert await rs.propose_replan("conv-host", goal["goal_id"], old_plan["plan_id"], "t",
                                   model_cfg={"model_id": "m"}, llm_client=client) is None
    assert gp_status(old_plan["plan_id"]) == "approved"

    # LLM 调用期间用户手动重置了计划 -> 二次复核放弃覆盖
    from db import goal_plan_store as gp
    concurrent_plan_id = {}

    def user_replanned():
        gp.supersede_plan(old_plan["plan_id"])
        other = gp.create_plan_with_steps("conv-host", goal["goal_id"], [{"title": "用户手动计划"}])
        concurrent_plan_id["id"] = other["plan_id"]

    racing = FakeLLM(_good_json(), on_call=user_replanned)
    assert await rs.propose_replan("conv-host", goal["goal_id"], old_plan["plan_id"], "t",
                                   model_cfg={"model_id": "m"}, llm_client=racing) is None
    assert gp.get_active_plan("conv-host")["plan_id"] == concurrent_plan_id["id"]


@pytest.mark.asyncio
async def test_propose_replan_budget_cap_stops_llm_calls(replan_db):
    goal, _, _ = _seed_active_goal("conv-cap")
    from db import goal_plan_store as gp

    current = gp.get_active_plan("conv-cap")
    client = FakeLLM(_good_json())
    for _ in range(rs.MAX_AUTO_REPLANS):
        prop = await rs.propose_replan("conv-cap", goal["goal_id"], current["plan_id"], "t",
                                       model_cfg={"model_id": "m"}, llm_client=client)
        assert prop is not None
        # 模拟用户批准了上一版修订计划、随后再次受阻
        current = gp.approve_plan(prop["new_plan_id"])
        assert current is not None

    assert client.calls == rs.MAX_AUTO_REPLANS
    assert rs.replan_budget_exhausted(goal["goal_id"]) is True
    # 第 4 次直接熔断，连 LLM 都不再调用
    assert await rs.propose_replan("conv-cap", goal["goal_id"], current["plan_id"], "t",
                                   model_cfg={"model_id": "m"}, llm_client=client) is None
    assert client.calls == rs.MAX_AUTO_REPLANS


@pytest.mark.asyncio
async def test_engine_stuck_branch_pauses_and_proposes(monkeypatch, tmp_workspace):
    """引擎级闭环：run_headless_once 假返回无进展 -> 租约收口暂停 -> propose_replan 被调用。"""
    from agent import goal_continuation_engine as eng_mod
    from db import goal_continuation

    import database as db
    eng = eng_mod.GoalContinuationEngine(poll_seconds=60)
    cid = db.create_conversation(title="重规划测试", mode="ssh")["id"]
    goal, old_plan, _ = _seed_active_goal(cid)
    # _execute 内部固定走 routes.agent 的全局/run 槽位，patch 成直接可用
    import routes.agent as ra
    monkeypatch.setattr(ra, "_acquire_global_run_slot", lambda: _async_val(True))
    monkeypatch.setattr(ra, "_acquire_run_slot", lambda *_a: _async_val(None))
    monkeypatch.setattr(ra, "_release_global_run_slot_sync", lambda: None)
    monkeypatch.setattr(ra, "_release_run_slot_sync", lambda *_a: None)
    monkeypatch.setattr("agent.goal_continuation_engine.run_headless_once", lambda **kw: _async_val(
        SimpleNamespace(state="completed", permission_requested=False, content="still stuck",
                        error="", cost={}, iterations=1)))

    from config import settings
    monkeypatch.setattr(settings, "agent_auto_replan_enabled", True, raising=False)
    called = {}

    async def fake_propose(c, g, p, reason):
        called["args"] = (c, g, p, reason)
        return {"new_plan_id": "fake-new"}

    import agent.replan_service as rps
    monkeypatch.setattr(rps, "propose_replan", fake_propose)
    monkeypatch.setattr(rps, "replan_budget_exhausted", lambda _gid: False)

    # prev_no_progress=1 -> 本轮无进展后达到阈值 2
    goal_continuation.ensure_tables()
    goal_continuation.claim(goal["goal_id"], now=1, interval=60)
    goal_continuation.finish(goal["goal_id"], expected_attempt=1, fingerprint="init",
                             progressed=False, next_run_at=0)
    cand = [c for c in goal_continuation.list_due(now=10**10, limit=5)
            if c["conversation_id"] == cid]
    assert len(cand) == 1
    await eng._execute(cand[0])
    row = goal_continuation.get(goal["goal_id"])
    assert row is not None and row["paused"] == 1
    assert row["stop_reason"] == "awaiting_replan_approval"
    assert called["args"][:3] == (cid, goal["goal_id"], old_plan["plan_id"])
    assert goal_continuation.list_due(now=10**10, limit=10) == []


async def _async_val(v):
    return v
