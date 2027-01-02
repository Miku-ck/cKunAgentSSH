"""统一动态计划存储 — 滚动合并锁定、原子确认、自动衔接与活动记录守卫。"""
from pathlib import Path

import pytest

import db as dbpkg
import db._conn as _conn_mod
from db import plan_store as ps
from db import goal_plan_store as gp


@pytest.fixture
def plan_db(tmp_workspace):
    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "unified-plan.db"
    dbpkg._close_all_connections()
    dbpkg.init_db(str(path))
    ps._reset_memo_for_tests()
    gp._reset_memo_for_tests()
    try:
        yield path
    finally:
        dbpkg._close_all_connections()
        if original:
            dbpkg.init_db(original)
        dbpkg._close_all_connections()
        ps._reset_memo_for_tests()
        gp._reset_memo_for_tests()


def test_compute_merged_steps_locks_completed_and_reuses_open_ids():
    old = [
        {"step_id": "s1", "ordinal": 1, "title": "备份", "detail": "old",
         "status": "completed", "evidence": "tar ok", "activity": [{"tool": "shell_exec"}]},
        {"step_id": "s2", "ordinal": 2, "title": "改配置", "detail": "",
         "status": "in_progress", "evidence": "", "activity": []},
        {"step_id": "s3", "ordinal": 3, "title": "重启", "detail": "",
         "status": "pending", "evidence": "", "activity": []},
        {"step_id": "s4", "ordinal": 4, "title": "验证", "detail": "",
         "status": "skipped", "evidence": "", "activity": []},
    ]
    items = [{"title": "下发新配置", "detail": "reload"}, {"title": "重启"}, {"title": "观察 5 分钟"}]
    merged = ps.compute_merged_steps(old, items)

    assert [s["ordinal"] for s in merged] == [1, 2, 3, 4, 5]
    # 已完成锁定在第 1 位，跳过锁定原位，证据与 activity 原样保留
    assert merged[0]["step_id"] == "s1" and merged[0]["status"] == "completed"
    assert merged[0]["evidence"] == "tar ok" and merged[0]["activity"] == [{"tool": "shell_exec"}]
    # 未填进非锁定槽位的 s4 被跳过步骤原位保留
    skipped = [s for s in merged if s["step_id"] == "s4"]
    assert len(skipped) == 1 and skipped[0]["status"] == "skipped"
    # 新项先按标题匹配剩余未完成步（"重启" 复用 s3）
    restart = next(s for s in merged if s["title"] == "重启")
    assert restart["step_id"] == "s3"
    # 改配置被替换标题后复用槽位（in_progress 保持进行中不被打断）
    new_first = next(s for s in merged if s["title"] == "下发新配置")
    assert new_first["step_id"] == "s2" and new_first["status"] == "in_progress"
    appended = [s for s in merged if s["title"] == "观察 5 分钟"]
    assert len(appended) == 1 and appended[0]["status"] == "pending"


def test_apply_plan_write_and_atomic_approve(plan_db):
    plan, steps, action = ps.apply_plan_write(
        "c1", "", [{"title": "A"}, {"title": "B"}], "awaiting_approval")
    assert action == "created" and plan["status"] == "awaiting_approval" and plan["version"] == 1

    # 确认门内模型原地改草稿：保持 awaiting_approval
    plan2, steps2, action2 = ps.apply_plan_write(
        "c1", "", [{"title": "A2"}, {"title": "B2"}], "awaiting_approval")
    assert action2 == "updated" and plan2["plan_id"] == plan["plan_id"]
    assert plan2["status"] == "awaiting_approval" and plan2["version"] == 2

    # 携带非法步骤（空列表/超长标题）的批准原子失败：状态与步骤均不变
    assert ps.approve_plan(plan["plan_id"], []) is None
    assert ps.approve_plan(plan["plan_id"], [{"title": "x" * 121}]) is None
    assert ps.get_plan(plan["plan_id"])["status"] == "awaiting_approval"
    assert [s["title"] for s in ps.get_steps(plan["plan_id"])] == ["A2", "B2"]

    approved = ps.approve_plan(plan["plan_id"], [{"title": "确认一步"}, {"title": "确认二步"}])
    assert approved is not None and approved["status"] == "active"
    assert approved["approved_by"] == "user" and approved["version"] == 3
    assert [s["title"] for s in ps.get_steps(plan["plan_id"])] == ["确认一步", "确认二步"]


def test_advance_step_auto_chain_and_auto_complete_not_touching_goal(plan_db):
    goal = gp.create_goal("c2", title="目标", statement="目标保持 draft")
    assert goal is not None
    plan, _, _ = ps.apply_plan_write("c2", goal["goal_id"], [
        {"title": "一"}, {"title": "二"}, {"title": "三"},
    ], "active")

    cur, nxt, done, err = ps.advance_step(plan["plan_id"], 1, "completed", evidence="ok")
    assert err == "" and cur["status"] == "completed" and done is False
    assert nxt is not None and nxt["ordinal"] == 2 and nxt["status"] == "in_progress"

    # 第 2 步跳过 → 自动认领第 3 步；第 3 步完成 → 计划整体 completed，Goal 状态不变
    _, nxt3, done2, _ = ps.advance_step(plan["plan_id"], 2, "skipped")
    assert done2 is False and nxt3 is not None and nxt3["ordinal"] == 3
    _, _, done3, _ = ps.advance_step(plan["plan_id"], 3, "completed")
    assert done3 is True
    assert ps.get_plan(plan["plan_id"])["status"] == "completed"
    assert ps.get_active_plan("c2") is None
    assert gp.get_goal_by_conversation("c2")["status"] == "draft"
    # 快照仍展示最近完成的计划供完成卡展示
    snap = ps.get_snapshot("c2")
    assert snap["plan"] is not None and snap["plan"]["status"] == "completed"

    # 已 completed 计划不能再 advance_step
    _, _, _, err2 = ps.advance_step(plan["plan_id"], 3, "completed")
    assert "不在执行中" in err2


def test_append_step_activity_caps_and_legacy_status_normalization(plan_db):
    plan, steps, _ = ps.apply_plan_write("c3", "", [{"title": "A"}], "active")
    sid = steps[0]["step_id"]
    ps.append_step_activity({sid: [{"summary": f"cmd-{i}"} for i in range(15)]})
    ps.append_step_activity({sid: [{"summary": f"cmd-{i}"} for i in range(15, 30)]})
    got = ps.get_steps(plan["plan_id"])[0]["activity"]
    assert len(got) == ps.MAX_STEP_ACTIVITY == 20
    assert got[0]["summary"] == "cmd-10" and got[-1]["summary"] == "cmd-29"

    # 直接模拟库内历史状态值，ensure_tables 归一到新口径
    conn = _conn_mod._get_conn()
    try:
        conn.execute("UPDATE goal_plan_plans SET status = 'approved' WHERE plan_id = ?", (plan["plan_id"],))
        conn.commit()
    finally:
        conn.close()
    ps._reset_memo_for_tests()
    ps.ensure_tables()
    assert ps.get_plan(plan["plan_id"])["status"] == "active"
