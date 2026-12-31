"""T6：计划批准前用户手动编辑步骤 — store 整表替换 + 路由门控。

守卫三件事：
- 仅 awaiting_approval 且步骤全 pending 可编辑；批准后/开始执行后一律拒绝；
- 整表替换保持序号连续（1..N）、状态 pending，保存不改变批准门状态；
- 输入校验（空标题/超长/空列表/超步数）拒绝，且失败不破坏原步骤表。
"""
from pathlib import Path

import pytest
from fastapi import HTTPException

import db as dbpkg
import db._conn as _conn_mod
from db import goal_plan_store as gp
from db import goal_replan_store as gr


@pytest.fixture
def gp_db(tmp_workspace):
    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "goal-plan-step-edit.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    gp._reset_memo_for_tests()
    gr._reset_memo_for_tests()
    try:
        yield path
    finally:
        dbpkg._close_all_connections()
        if original:
            dbpkg.init_db(original)
        dbpkg._close_all_connections()
        gp._reset_memo_for_tests()
        gr._reset_memo_for_tests()


def _plan_with_steps(cid="conv-edit"):
    goal = gp.create_goal(cid, title="清理", statement="磁盘错误归零")
    assert goal is not None
    plan = gp.create_plan_with_steps(
        cid, goal["goal_id"],
        [{"title": "定位", "detail": "看 dmesg"}, {"title": "修复", "detail": ""}],
    )
    assert plan is not None and plan["status"] == "awaiting_approval"
    return goal, plan


def test_replace_reorders_and_keeps_awaiting_approval(gp_db):
    goal, plan = _plan_with_steps()
    steps, reason = gp.replace_plan_steps(plan["plan_id"], [
        {"title": " 检查磁盘 ", "detail": " df -h "},
        {"title": "修复文件系统", "detail": "fsck"},
        {"title": "复核", "detail": ""},
    ])
    assert reason == "" and steps is not None
    assert [s["ordinal"] for s in steps] == [1, 2, 3]
    assert [s["title"] for s in steps] == ["检查磁盘", "修复文件系统", "复核"]
    assert [s["detail"] for s in steps] == ["df -h", "fsck", ""]
    assert all(s["status"] == "pending" for s in steps)
    # 保存不改变批准门：计划仍待批准，随后仍可被用户批准
    current = gp.get_plan(plan["plan_id"])
    assert current["status"] == "awaiting_approval" and current["approved_by"] == ""
    approved = gp.approve_plan(plan["plan_id"])
    assert approved is not None and approved["approved_by"] == "user"
    # 批准后的步骤即编辑后的版本
    assert [s["title"] for s in gp.get_steps(plan["plan_id"])] == [
        "检查磁盘", "修复文件系统", "复核"]


def test_replace_rejects_after_approval_or_step_started(gp_db):
    goal, plan = _plan_with_steps("conv-approved")
    assert gp.approve_plan(plan["plan_id"]) is not None
    steps, reason = gp.replace_plan_steps(plan["plan_id"], [{"title": "改"}])
    assert steps is None and "待批准" in reason
    # 原步骤表未被破坏
    assert [s["title"] for s in gp.get_steps(plan["plan_id"])] == ["定位", "修复"]

    # 另一份待批计划但已有步骤开始执行（防御路径）：同样拒绝
    _, plan2 = _plan_with_steps("conv-started")
    first = gp.get_steps(plan2["plan_id"])[0]
    moved, err = gp.update_step_status(first["step_id"], "in_progress")
    assert moved is not None and err == ""
    steps, reason = gp.replace_plan_steps(plan2["plan_id"], [{"title": "改"}])
    assert steps is None and "开始执行" in reason
    assert [s["title"] for s in gp.get_steps(plan2["plan_id"])] == ["定位", "修复"]


def test_replace_validates_input_without_touching_steps(gp_db):
    _, plan = _plan_with_steps("conv-invalid")
    before = [s["title"] for s in gp.get_steps(plan["plan_id"])]

    steps, reason = gp.replace_plan_steps(plan["plan_id"], [{"title": "  "}])
    assert steps is None and "标题不能为空" in reason
    steps, reason = gp.replace_plan_steps(plan["plan_id"], [])
    assert steps is None and "至少需要一步" in reason
    steps, reason = gp.replace_plan_steps(plan["plan_id"], [{"title": "x" * 121}])
    assert steps is None and "标题超过" in reason
    steps, reason = gp.replace_plan_steps(plan["plan_id"], [{"title": "x", "detail": "y" * 1001}])
    assert steps is None and "说明超过" in reason
    steps, reason = gp.replace_plan_steps(plan["plan_id"], [{"title": f"步{i}"} for i in range(31)])
    assert steps is None and "不能超过" in reason
    steps, reason = gp.replace_plan_steps("missing-plan", [{"title": "x"}])
    assert steps is None and "待批准" in reason
    assert [s["title"] for s in gp.get_steps(plan["plan_id"])] == before


@pytest.mark.asyncio
async def test_route_edit_steps_gate_and_errors(gp_db):
    from routes.goal_plan import PlanStepInput, PlanStepsRequest, replace_plan_steps
    _, plan = _plan_with_steps("conv-route")
    req = PlanStepsRequest(steps=[
        PlanStepInput(title="新第一步", detail="说明"),
        PlanStepInput(title="新第二步"),
    ])
    out = await replace_plan_steps(plan["plan_id"], req)
    assert out["plan"]["plan_id"] == plan["plan_id"]
    assert out["plan"]["status"] == "awaiting_approval"
    assert [(s["ordinal"], s["title"]) for s in out["steps"]] == [
        (1, "新第一步"), (2, "新第二步")]

    # 空白标题：路由层 400（Pydantic 只拦空串长度，纯空白由 store 判）
    with pytest.raises(HTTPException) as exc:
        await replace_plan_steps(plan["plan_id"], PlanStepsRequest(
            steps=[PlanStepInput(title="   ")]))
    assert exc.value.status_code == 400

    # 批准后不可再编辑：409
    assert gp.approve_plan(plan["plan_id"]) is not None
    with pytest.raises(HTTPException) as exc:
        await replace_plan_steps(plan["plan_id"], PlanStepsRequest(
            steps=[PlanStepInput(title="迟到编辑")]))
    assert exc.value.status_code == 409
    assert [s["title"] for s in gp.get_steps(plan["plan_id"])] == ["新第一步", "新第二步"]


@pytest.mark.asyncio
async def test_edit_and_approve_recompute_proposal_diff(gp_db, monkeypatch):
    """T6 补强：编辑步骤保存即重算提案 diff；批准时以最终版本再确认一次。"""
    from agent import replan_service as rs
    from routes import goal_plan as routes
    from routes.goal_plan import PlanStepInput, PlanStepsRequest, approve_plan, replace_plan_steps

    monkeypatch.setattr(routes, "_wake_engine", lambda: None)
    goal, old_plan = _plan_with_steps("conv-diff")  # 旧计划步骤：定位 / 修复
    assert gp.approve_plan(old_plan["plan_id"]) is not None
    assert gp.supersede_plan(old_plan["plan_id"]) is True
    new_plan = gp.create_plan_with_steps(
        "conv-diff", goal["goal_id"],
        [{"title": "定位", "detail": ""}, {"title": "回滚配置", "detail": ""}],
    )
    assert new_plan is not None and new_plan["status"] == "awaiting_approval"
    old_steps = gp.get_steps(old_plan["plan_id"])
    new_steps = gp.get_steps(new_plan["plan_id"])
    proposal = gr.create_proposal(
        goal_id=goal["goal_id"], conversation_id="conv-diff",
        old_plan_id=old_plan["plan_id"], new_plan_id=new_plan["plan_id"],
        reason="步骤受阻", diff=rs.diff_plans(old_steps, new_steps), replan_seq=1,
    )
    assert proposal is not None

    # 保存编辑：diff 立即按「旧计划 vs 编辑后步骤」重算并写回提案审计行
    await replace_plan_steps(new_plan["plan_id"], PlanStepsRequest(steps=[
        PlanStepInput(title="定位", detail="看 dmesg"),
        PlanStepInput(title="清理日志", detail=""),
        PlanStepInput(title="复核", detail=""),
    ]))
    refreshed = gr.get_proposal(proposal["id"])
    assert refreshed["diff"]["modified"] == [{"old": "修复", "new": "清理日志"}]
    assert refreshed["diff"]["added"] == ["复核"]
    assert refreshed["diff"]["removed"] == []

    # 模拟提案 diff 陈旧（如旧版本遗留）：批准路由以最终批准步骤再重算一次
    gr.update_diff(proposal["id"], {"added": ["陈旧"], "removed": [], "modified": []})
    approved = await approve_plan(new_plan["plan_id"])
    assert approved["status"] == "approved" and approved["approved_by"] == "user"
    final = gr.get_proposal(proposal["id"])
    assert final["diff"]["modified"] == [{"old": "修复", "new": "清理日志"}]
    assert final["diff"]["added"] == ["复核"]
    # 重算不改变提案身份/计数与提案归属
    assert final["new_plan_id"] == new_plan["plan_id"]
    assert gr.count_auto_proposals(goal["goal_id"]) == 1
