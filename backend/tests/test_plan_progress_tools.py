"""plan_progress 与 plan_write / plan_step 工具行为守卫。"""
from pathlib import Path
from types import SimpleNamespace

import pytest

import db as dbpkg
import db._conn as _conn_mod
from agent.plan_progress import (
    build_step_evidence, is_major_change, plan_wrapup_prompt, record_plan_activity,
    sync_plan_progress,
)
from agent.tools import ToolContext
from agent.tools.builtin.goal_plan_tools import PlanStepTool, PlanWriteTool
from db import goal_plan_store as gp


@pytest.fixture
def plan_db(tmp_workspace):
    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "plan-tools.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    gp._reset_memo_for_tests()
    try:
        yield path
    finally:
        dbpkg._close_all_connections()
        if original:
            dbpkg.init_db(original)
        dbpkg._close_all_connections()
        gp._reset_memo_for_tests()


def _tctx(cid: str, meta: dict) -> ToolContext:
    return ToolContext(conversation_id=cid, metadata=meta, agent_run_id="run-t")


@pytest.mark.asyncio
async def test_plan_write_confirmation_gate_vs_direct_active(plan_db):
    tool = PlanWriteTool()

    # 显式 Plan 入口 / 确认门开启 → awaiting_approval + _plan_gate_stop
    meta1 = {"plan_requires_confirmation": True, "permission_mode": "plan"}
    r1 = await tool.execute(_tctx("c-g1", meta1), steps=[{"title": "备份"}, {"title": "变更"}])
    assert r1.success and meta1["_plan_gate_stop"] is True
    assert "本轮将停止" in r1.output
    assert meta1["plan_active_turn"] is False and meta1["permission_mode"] == "plan"
    assert gp.get_active_plan("c-g1")["status"] == "awaiting_approval"

    # 待确认草稿原地修改：仍待确认但不强制置 _plan_gate_stop（供答疑平滑收尾）
    meta1.pop("_plan_gate_stop")
    r1b = await tool.execute(_tctx("c-g1", meta1), steps=[{"title": "改后备份"}, {"title": "变更"}])
    assert r1b.success and "_plan_gate_stop" not in meta1
    assert "简要说明" in r1b.output and "本轮将停止" not in r1b.output
    assert gp.get_active_plan("c-g1")["status"] == "awaiting_approval"

    # 普通低风险任务：直接 active 并开跑
    meta2 = {}
    r2 = await tool.execute(_tctx("c-a1", meta2), steps=[{"title": "清理缓存"}])
    assert r2.success and "_plan_gate_stop" not in meta2
    assert meta2["plan_active_turn"] is True and meta2["_current_step_no"] == 1
    assert gp.get_active_plan("c-a1")["status"] == "active"


@pytest.mark.asyncio
async def test_plan_write_major_change_and_minor_roll(plan_db):
    # 先建 4 步并确认/直接生效，完成 2 步
    meta = {"plan_active_turn": True}
    w = PlanWriteTool()
    await w.execute(_tctx("c-major", meta), steps=[
        {"title": "检查 10.0.0.1"}, {"title": "备份"}, {"title": "重启服务"}, {"title": "验证"},
    ])
    s = PlanStepTool()
    await s.execute(_tctx("c-major", meta), step_no=1, to_status="completed")
    await s.execute(_tctx("c-major", meta), step_no=2, to_status="completed")

    # 普通滚动：保留「重启服务」只改 detail → 仍 active
    r_ok = await w.execute(_tctx("c-major", meta), steps=[
        {"title": "重启服务", "detail": "改为灰度重启"}, {"title": "验证"},
    ])
    assert r_ok.success and gp.get_active_plan("c-major")["status"] == "active"

    # 大改：新增目标主机 10.0.0.2 → 退回 awaiting_approval + 停轮
    r_major = await w.execute(_tctx("c-major", meta), steps=[
        {"title": "重启服务"}, {"title": "登录 10.0.0.2 下发配置"},
    ])
    assert r_major.success and meta.get("_plan_gate_stop") is True
    assert meta.get("_plan_gate_major_reason") and "本轮将停止" in r_major.output
    assert gp.get_active_plan("c-major")["status"] == "awaiting_approval"


def test_fill_run_metadata_primes_current_step_without_mutating_db(plan_db):
    from routes._goal_plan_setup import fill_run_metadata, load_goal_plan_state

    cid = "c-prime"
    goal = gp.create_goal(cid, "目标", "按步骤变更")
    plan = gp.create_plan_with_steps(
        cid, goal["goal_id"], [{"title": "第一步"}, {"title": "第二步"}, {"title": "第三步"}],
        status="active", approved_by="user",
    )
    steps = gp.get_steps(plan["plan_id"])
    gp.update_step_status(steps[0]["step_id"], "in_progress")

    md: dict = {"_current_step_no": 0}
    fill_run_metadata(md, load_goal_plan_state(cid))
    assert md["_current_step_no"] == 1 and md["_plan_current_step_title"] == "第一步"

    gp.update_step_status(steps[0]["step_id"], "completed")
    gp.update_step_status(steps[1]["step_id"], "in_progress")
    md2: dict = {}
    fill_run_metadata(md2, load_goal_plan_state(cid))
    assert md2["_current_step_no"] == 2 and md2["_plan_current_step_title"] == "第二步"
    statuses = [s["status"] for s in gp.get_steps(plan["plan_id"])]
    assert statuses == ["completed", "in_progress", "pending"]


def test_is_major_change_rules():
    old = [
        {"title": "A", "status": "completed"}, {"title": "B", "status": "completed"},
        {"title": "C", "status": "pending"}, {"title": "D", "status": "pending"},
    ]
    major, reason = is_major_change(old, [{"title": "X"}, {"title": "Y"}, {"title": "Z"}])
    assert major and "替换比例" in reason
    ok, _ = is_major_change(old, [{"title": "C"}, {"title": "D"}])
    assert not ok
    mh, _ = is_major_change([{"title": "查 host=web01", "status": "pending"}],
                            [{"title": "查 host=web02"}], target_host="web01")
    assert mh


@pytest.mark.asyncio
async def test_plan_step_evidence_auto_summary_and_blocked_validation(plan_db):
    meta: dict = {"plan_active_turn": True}
    await PlanWriteTool().execute(_tctx("c-ev", meta), steps=[{"title": "改配置"}, {"title": "验证"}])

    # 非激活轮次不采集 activity
    idle_meta: dict = {}
    record_plan_activity(SimpleNamespace(metadata=idle_meta), "shell_exec", {"command": "ls"}, True, "ok")
    assert "_plan_obs_buf" not in idle_meta

    record_plan_activity(SimpleNamespace(metadata=meta), "shell_exec", {"command": "nginx -t"}, True, "ok")
    s = PlanStepTool()
    r_bad = await s.execute(_tctx("c-ev", meta), step_no=True, to_status="completed")
    assert not r_bad.success
    r_blk = await s.execute(_tctx("c-ev", meta), step_no=1, to_status="blocked", note=" ")
    assert not r_blk.success

    r1 = await s.execute(_tctx("c-ev", meta), step_no=1, to_status="completed", note="配置校验通过")
    assert r1.success and "已自动推进到第 2 步" in r1.output
    steps = gp.get_steps(gp.get_active_plan("c-ev")["plan_id"])
    assert "nginx -t" in steps[0]["evidence"] and "配置校验通过" in steps[0]["evidence"]
    assert steps[0]["activity"] and steps[0]["activity"][0]["summary"] == "nginx -t"


@pytest.mark.asyncio
async def test_sync_plan_progress_claims_first_pending_and_wrapup_once(plan_db):
    meta: dict = {}
    await PlanWriteTool().execute(_tctx("c-sync", meta), steps=[{"title": "第一步"}, {"title": "第二步"}])
    ctx = SimpleNamespace(metadata=meta, conversation_id="c-sync", run_id="r1", iteration=0)
    record_plan_activity(ctx, "shell_exec", {"command": "uname -a"}, True, "ok")
    snap = await sync_plan_progress(ctx, force=False)
    assert snap is not None
    in_prog = [s for s in snap["steps"] if s["status"] == "in_progress"]
    assert len(in_prog) == 1 and in_prog[0]["ordinal"] == 1
    assert meta["_current_step_no"] == 1

    p1 = plan_wrapup_prompt(ctx)
    assert "第 1 步" in p1 and plan_wrapup_prompt(ctx) == ""
    assert build_step_evidence({"title": "x", "activity": []}) != ""
