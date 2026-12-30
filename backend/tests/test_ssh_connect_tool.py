"""ssh_list_saved / ssh_connect 与 SessionBindingRein 测试。"""
from types import SimpleNamespace

import pytest

from agent.harness.contracts import ReinPoint, RunContext
from agent.harness.reins.defaults import create_default_reins
from agent.harness.reins.plan_mode import classify_plan_action
from agent.harness.reins.session_binding import SessionBindingRein
from agent.tools import ToolContext
from agent.tools.builtin.ssh_connect import (
    SshConnectTool,
    SshListSavedTool,
    _CONV_SESSIONS,
    resolve_conversation_session,
)


class _FakeBridge:
    def __init__(self):
        self.online = True
        self.conns = [
            {"id": "c-1", "name": "dev-box", "host": "example.internal", "port": 22,
             "username": "ops", "environment": "test", "password": "should-not-leak"},
        ]
        self.connect_calls = []
        self.session_alive = True

    def is_available(self):
        return self.online

    async def list_connections(self, timeout=10.0):
        return self.conns

    async def connect_ssh(self, connection_id, timeout=45.0):
        self.connect_calls.append(connection_id)
        return {"success": True, "sessionId": "ssh-bridge-999", "name": "dev-box"}

    async def session_info(self, session_id, timeout=2.0):
        if not self.session_alive:
            raise RuntimeError("404 session missing")
        return {"connectionId": "c-1", "host": "example.internal", "environment": "test"}


@pytest.fixture
def fake_bridge(monkeypatch):
    b = _FakeBridge()
    monkeypatch.setattr("agent.tools.builtin.ssh_connect._bridge", lambda: b)
    _CONV_SESSIONS.clear()
    yield b
    _CONV_SESSIONS.clear()


@pytest.mark.asyncio
async def test_ssh_list_saved_strips_credentials(fake_bridge):
    t = SshListSavedTool()
    res = await t.execute(ToolContext(), keyword="dev")
    assert res.success is True
    assert "c-1" in res.output and "ops@example.internal:22" in res.output
    assert "should-not-leak" not in res.output and "password" not in res.output

    kw_miss = await t.execute(ToolContext(), keyword="nonexistent-host")
    assert kw_miss.success and "没有找到" in kw_miss.output


@pytest.mark.asyncio
async def test_ssh_list_saved_bridge_offline_fails_closed(fake_bridge):
    fake_bridge.online = False
    res = await SshListSavedTool().execute(ToolContext())
    assert res.success is False and "Bridge" in res.error


@pytest.mark.asyncio
async def test_ssh_connect_sets_pending_binding_and_rein_applies(fake_bridge):
    # monkeypatch refresh_host_profile 走纯解析结果，不真连 SSH
    import agent.host_profile as hp
    async def fake_refresh(ctx):
        return "[目标机环境] 发行版: Ubuntu 22.04"
    orig = hp.refresh_host_profile
    hp.refresh_host_profile = fake_refresh
    try:
        t = SshConnectTool()
        ctx = ToolContext(conversation_id="conv-1", agent_run_id="r-1", ssh_session_id="",
                          env_binding={})
        res = await t.execute(ctx, connection_id="c-1")
        assert res.success is True, res.error
        assert "ssh-bridge-999" in res.output and "Ubuntu 22.04" in res.output
        pend = ctx.env_binding.get("pending_session")
        assert pend and pend["session_id"] == "ssh-bridge-999" and pend["host"] == "example.internal"
        assert ctx.ssh_session_id == "", "工具本身不直接改 ToolContext，由 SessionBindingRein 统一写 RunContext"
    finally:
        hp.refresh_host_profile = orig

    run_ctx = RunContext(run_id="r-1", task="查日志", conversation_id="conv-1",
                         system_prompt="", history=[], memories=[], config=SimpleNamespace())
    run_ctx.metadata["env_binding"] = ctx.env_binding
    rein = SessionBindingRein()
    decision = await rein.check(run_ctx)
    assert decision.intercepted is False and decision.inject_messages == []
    assert run_ctx.ssh_session_id == "ssh-bridge-999"
    assert run_ctx.metadata["target_host"] == "example.internal"
    # 只消费一次：再次 check 不重复改写
    run_ctx.ssh_session_id = "manual-other"
    await rein.check(run_ctx)
    assert run_ctx.ssh_session_id == "manual-other"


@pytest.mark.asyncio
async def test_ssh_connect_unknown_id_rejected(fake_bridge):
    res = await SshConnectTool().execute(ToolContext(), connection_id="missing")
    assert res.success is False and "ssh_list_saved" in res.error
    assert fake_bridge.connect_calls == []


@pytest.mark.asyncio
async def test_conversation_session_followup_reuses_alive_session(fake_bridge):
    sid = await resolve_conversation_session("conv-x", "ssh-explicit", bridge=fake_bridge)
    assert sid == "ssh-explicit"

    fake_bridge.connect_calls.clear()
    # 模拟已缓存桥接会话
    _CONV_SESSIONS["conv-x"] = (10**9, "ssh-bridge-777", {"host": "h"})
    sid2 = await resolve_conversation_session("conv-x", "", bridge=fake_bridge)
    assert sid2 == "ssh-bridge-777"

    fake_bridge.session_alive = False
    sid3 = await resolve_conversation_session("conv-x", "", bridge=fake_bridge)
    assert sid3 == "" and "conv-x" not in _CONV_SESSIONS


def test_plan_mode_blocks_ssh_connect_but_allows_list_saved():
    allowed, reason = classify_plan_action("ssh_connect", {"connection_id": "c-1"}, None)
    assert allowed is False and "计划模式" in reason
    ok_list, _ = classify_plan_action("ssh_list_saved", {}, None)
    assert ok_list is True


def test_session_binding_rein_registered_in_default_reins():
    reins = create_default_reins()
    assert any(isinstance(i, SessionBindingRein) for i in reins._interceptors[ReinPoint.POST_TOOL_CALL])
