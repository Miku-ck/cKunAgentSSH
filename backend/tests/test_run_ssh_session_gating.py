"""M-2：缓存 SSH 会话自动沿用必须与 ssh_connect 工具可用性同源。"""
from types import SimpleNamespace

import pytest

from agent.run_assembly import resolve_run_ssh_session
from agent.tools.builtin import ssh_connect as ssh_connect_mod
from routes.agent import AgentRunRequest


@pytest.mark.asyncio
async def test_inherit_ssh_session_follows_tool_availability(monkeypatch):
    calls = []

    async def fake_resolve(conversation_id, explicit):
        calls.append((conversation_id, explicit))
        return "cached-sid"

    monkeypatch.setattr(ssh_connect_mod, "resolve_conversation_session", fake_resolve)
    policy = SimpleNamespace(tool_names=None)

    # 工具可用且未关闭沿用 → 沿用缓存会话
    sid, ready = await resolve_run_ssh_session("c1", "", policy, True)
    assert (sid, ready) == ("cached-sid", True)
    assert calls == [("c1", "")]

    # enable_tools=False（含对话任务）→ 不读缓存，ssh 工具不可用
    calls.clear()
    sid, ready = await resolve_run_ssh_session("c1", "", policy, False)
    assert (sid, ready) == ("", False)
    assert calls == []

    # 专家禁用 ssh_connect → 不读缓存，绝不把远程会话套到本机执行面
    limited = SimpleNamespace(tool_names=frozenset({"local_shell"}))
    sid, ready = await resolve_run_ssh_session("c1", "", limited, True)
    assert (sid, ready) == ("", False)
    assert calls == []

    # 显式关闭沿用 → 不读缓存，但工具本身仍可用
    sid, ready = await resolve_run_ssh_session("c1", "", policy, True, inherit_ssh_session=False)
    assert (sid, ready) == ("", True)
    assert calls == []


@pytest.mark.asyncio
async def test_explicit_ssh_session_survives_inherit_off_and_policy_limit(monkeypatch):
    async def fail_if_called(*_args):
        raise AssertionError("显式传入会话时不应查缓存")

    monkeypatch.setattr(ssh_connect_mod, "resolve_conversation_session", fail_if_called)
    limited = SimpleNamespace(tool_names=frozenset({"local_shell"}))

    sid, ready = await resolve_run_ssh_session(
        "c1", "  explicit-sid  ", limited, True, inherit_ssh_session=False)
    assert (sid, ready) == ("explicit-sid", False)


def test_agent_run_request_declares_inherit_ssh_session():
    req = AgentRunRequest(task="hi", conversation_id="c1")
    assert req.inherit_ssh_session is True
    req_off = AgentRunRequest(task="hi", conversation_id="c1", inherit_ssh_session=False)
    assert req_off.inherit_ssh_session is False
