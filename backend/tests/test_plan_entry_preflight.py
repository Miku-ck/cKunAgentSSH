"""/agent/run 手写草稿与 execute_plan_id 入口的前置副作用守卫。

P2-1：手写草稿落 active 计划必须先于所有 preflight 早退（setup 异常、并发闸 429/409、
附件 400）之后执行，且处于槽位释放保护内；create_plan_with_steps 返回 None 时显式报错，
不得静默继续或泄漏运行占位。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import database as db
import db._conn as _conn_mod
from db import goal_plan_store
from routes import agent as ra
from routes.agent import AgentRunRequest


@pytest.fixture
def plan_entry_env(tmp_workspace, monkeypatch):
    original = _conn_mod._db_path
    path = Path(tmp_workspace) / "plan-entry.db"
    db._close_all_connections()
    db.init_db(str(path))
    goal_plan_store._reset_memo_for_tests()

    monkeypatch.setattr(ra, "_global_run_count", 0)
    ra._in_flight_runs.clear()
    monkeypatch.setattr(ra, "_get_model_config", lambda _mid: {
        "id": "test-model", "model_id": "test-model", "name": "test-model",
        "base_url": "http://127.0.0.1:9/v1", "api_key": "EMPTY",
        "max_tokens": 8192, "max_output_tokens": 4096, "reasoning_tokens": None,
        "temperature": 0.3, "top_p": 0.9, "supports_tool_calling": True,
    })
    monkeypatch.setattr(ra, "get_global_tick", lambda: SimpleNamespace(ensure_started=lambda: None))
    monkeypatch.setattr(ra, "_retrieve_memory_contents", _empty_memories)

    import agent.run_assembly as run_assembly
    import agent.runtime_env as runtime_env
    from agent.prompt_builder import build_system_prompt_sections as real_build_prompt

    async def _no_plugins(*_a, **_k):
        return [], []

    async def _no_profile(*_a, **_k):
        return "", "", SimpleNamespace(local_exec_ready=False)

    monkeypatch.setattr(run_assembly, "build_plugin_tools", _no_plugins)
    monkeypatch.setattr(runtime_env, "setup_profile_and_runtime", _no_profile)

    prompt_goal_texts: list[str] = []

    def _spy_build_prompt(*args, **kw):
        prompt_goal_texts.append(str(kw.get("goal_text") or ""))
        return real_build_prompt(*args, **kw)

    import agent.prompt_builder as prompt_builder
    monkeypatch.setattr(prompt_builder, "build_system_prompt_sections", _spy_build_prompt)

    try:
        yield SimpleNamespace(prompt_goal_texts=prompt_goal_texts)
    finally:
        ra._in_flight_runs.clear()
        db._close_all_connections()
        if original:
            db.init_db(original)
        db._close_all_connections()
        goal_plan_store._reset_memo_for_tests()


async def _empty_memories(*_a, **_k):
    return []


def _req(cid: str, **kw) -> AgentRunRequest:
    base = {"task": "按计划执行配置变更", "conversation_id": cid, "model_id": "test-model"}
    base.update(kw)
    return AgentRunRequest(**base)


def _seed_old_plan(cid: str) -> dict:
    goal = goal_plan_store.create_goal(cid, "旧目标", "先确认再变更")
    plan = goal_plan_store.create_plan_with_steps(
        cid, goal["goal_id"], [{"title": "旧步骤一"}, {"title": "旧步骤二"}])
    assert plan and plan["status"] == "awaiting_approval"
    return plan


@pytest.mark.asyncio
async def test_plan_draft_not_written_when_global_slot_full(plan_entry_env, monkeypatch):
    cid = db.create_conversation("并发闸满")["id"]
    old = _seed_old_plan(cid)
    monkeypatch.setattr(ra, "_acquire_global_run_slot", lambda: _async_return(False))

    with pytest.raises(HTTPException) as ei:
        await ra.agent_run(_req(cid, plan_draft_steps=["新步骤"]), SimpleNamespace())
    assert ei.value.status_code == 429
    still = goal_plan_store.get_plan(old["plan_id"])
    assert still and still["status"] == "awaiting_approval"


@pytest.mark.asyncio
async def test_plan_draft_not_written_when_conversation_conflict(plan_entry_env, monkeypatch):
    cid = db.create_conversation("会话冲突")["id"]
    old = _seed_old_plan(cid)
    monkeypatch.setattr(ra, "_acquire_global_run_slot", lambda: _async_return(True))
    monkeypatch.setattr(ra, "_acquire_run_slot", lambda *_a: _async_return("other-run"))

    with pytest.raises(HTTPException) as ei:
        await ra.agent_run(_req(cid, plan_draft_steps=["新步骤"]), SimpleNamespace())
    assert ei.value.status_code == 409
    assert goal_plan_store.get_plan(old["plan_id"])["status"] == "awaiting_approval"
    assert ra._global_run_count == 0


@pytest.mark.asyncio
async def test_plan_draft_not_written_when_setup_gather_fails(plan_entry_env, monkeypatch):
    cid = db.create_conversation("setup失败")["id"]
    old = _seed_old_plan(cid)

    def _boom(*_a, **_k):
        raise RuntimeError("history read failed")

    monkeypatch.setattr(ra.db, "get_recent_messages", _boom)

    with pytest.raises(RuntimeError):
        await ra.agent_run(_req(cid, plan_draft_steps=["新步骤"]), SimpleNamespace())
    assert goal_plan_store.get_plan(old["plan_id"])["status"] == "awaiting_approval"
    assert goal_plan_store.get_active_plan(cid)["plan_id"] == old["plan_id"]


@pytest.mark.asyncio
async def test_plan_draft_create_failure_releases_slots(plan_entry_env, monkeypatch):
    cid = db.create_conversation("草稿落库失败")["id"]
    _seed_old_plan(cid)
    monkeypatch.setattr(goal_plan_store, "create_plan_with_steps", lambda *_a, **_k: None)

    with pytest.raises(HTTPException) as ei:
        await ra.agent_run(_req(cid, plan_draft_steps=["新步骤"]), SimpleNamespace())
    assert ei.value.status_code == 500
    assert cid not in ra._in_flight_runs
    assert ra._global_run_count == 0


@pytest.mark.asyncio
async def test_plan_draft_success_creates_active_and_refreshes_prompt(plan_entry_env):
    cid = db.create_conversation("草稿成功")["id"]
    old = _seed_old_plan(cid)

    resp = await ra.agent_run(
        _req(cid, plan_draft_steps=[" 备份配置 ", "下发配置"], permission_mode="auto"),
        SimpleNamespace(),
    )
    try:
        assert hasattr(resp, "body_iterator")
        assert goal_plan_store.get_plan(old["plan_id"])["status"] == "abandoned"
        active = goal_plan_store.get_active_plan(cid)
        assert active and active["status"] == "active" and active["approved_by"] == "user"
        assert active["plan_id"] != old["plan_id"]
        assert active["supersedes_plan_id"] == old["plan_id"]
        titles = [s["title"] for s in goal_plan_store.get_steps(active["plan_id"])]
        assert titles == ["备份配置", "下发配置"]
        assert plan_entry_env.prompt_goal_texts[-1].find("备份配置") >= 0
        assert "待用户确认" not in plan_entry_env.prompt_goal_texts[-1]
        assert cid in ra._in_flight_runs
    finally:
        rid = ra._in_flight_runs.get(cid, "")
        ra._release_run_slot_sync(cid, rid)
        ra._release_global_run_slot_sync()


@pytest.mark.asyncio
async def test_execute_plan_id_rejects_invalid_plan_without_touching_old(plan_entry_env):
    cid = db.create_conversation("execute_plan_id 无效")["id"]
    old = _seed_old_plan(cid)

    with pytest.raises(HTTPException) as ei:
        await ra.agent_run(_req(cid, execute_plan_id="missing-plan"), SimpleNamespace())
    assert ei.value.status_code == 409
    assert goal_plan_store.get_plan(old["plan_id"])["status"] == "awaiting_approval"
    assert cid not in ra._in_flight_runs
    assert ra._global_run_count == 0


async def _async_return(value):
    return value
