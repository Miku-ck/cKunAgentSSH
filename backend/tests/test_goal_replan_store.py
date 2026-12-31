"""goal_replan_store 独立存储域：建表幂等、唯一约束防重复提案、按 goal/会话查询。"""
from pathlib import Path

import pytest


@pytest.fixture
def replan_db(tmp_workspace):
    import db as dbpkg
    import db._conn as _conn_mod
    from db import goal_plan_store as gp
    from db import goal_replan_store as gr

    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "goal-replan.db"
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


def test_create_and_query_proposal(replan_db):
    from db import goal_replan_store as gr

    gr.ensure_tables()  # 重复调用幂等
    p1 = gr.create_proposal(
        goal_id="g1", conversation_id="c1", old_plan_id="p-old", new_plan_id="p-new",
        reason="连续2轮无进展", diff={"added": ["回滚配置"], "removed": ["重启"], "modified": []},
        replan_seq=1,
    )
    assert p1 is not None
    assert p1["diff"]["added"] == ["回滚配置"]
    assert gr.count_auto_proposals("g1") == 1
    assert gr.list_for_goal("g1")[0]["id"] == p1["id"]

    # 同一旧计划重复提案被唯一约束拒绝（不覆盖第一条）
    dup = gr.create_proposal(
        goal_id="g1", conversation_id="c1", old_plan_id="p-old", new_plan_id="p-other",
        reason="重复", diff={}, replan_seq=2,
    )
    assert dup is None
    assert gr.count_auto_proposals("g1") == 1

    # 第二次修订基于另一旧计划 -> 正常落库且 latest 指向最新
    p2 = gr.create_proposal(
        goal_id="g1", conversation_id="c1", old_plan_id="p-new", new_plan_id="p-new2",
        reason="再次受阻", diff={"added": ["降级方案"]}, replan_seq=2,
    )
    assert p2 is not None
    assert gr.count_auto_proposals("g1") == 2
    latest = gr.latest_for_conversation("c1")
    assert latest is not None and latest["new_plan_id"] == "p-new2"
    assert gr.latest_for_conversation("c-none") is None
    assert gr.get_proposal("missing-id") is None


def test_invalid_input_rejected(replan_db):
    from db import goal_replan_store as gr
    assert gr.create_proposal(
        goal_id="", conversation_id="c1", old_plan_id="p1", new_plan_id="p2",
        reason="", diff={}, replan_seq=1,
    ) is None
