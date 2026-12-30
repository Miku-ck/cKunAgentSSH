"""[运行环境] 执行面汇总与提示段组装测试（agent/runtime_env.py）。"""
from types import SimpleNamespace

import pytest

from agent.host_profile import NO_SESSION_TEXT
from agent.prompt_builder import build_system_prompt_sections
from agent.runtime_env import (
    ExecutionSurfaces,
    build_runtime_env_text,
    collect_execution_surfaces,
    format_local_probe,
    setup_profile_and_runtime,
)
from agent_trace.context_meta import build_context_meta


def _req(**kw):
    base = {"task": "查询本机 deepseek harness", "system_prompt": "", "ssh_session_id": ""}
    base.update(kw)
    return SimpleNamespace(**base)


def test_no_ssh_runtime_env_states_fail_closed_and_no_local_channel():
    text = build_runtime_env_text(ExecutionSurfaces())
    assert text.startswith("[运行环境]")
    assert "未连接 SSH 会话" in text
    assert "local_shell 不可用" in text or "未开启" in text
    assert "web_search" in text
    # 不再用旧文案一句「不会执行任何本地命令」抹掉联网/知识库能力
    assert "不会在后端主机本地执行任何命令" not in text


def test_local_exec_ready_distinguishes_local_shell_from_shell_exec():
    probe = {"platform_label": "Windows", "release": "10.0.22631", "shell_label": "cmd.exe"}
    s = ExecutionSurfaces(
        bridge_online=True, local_exec_ready=True, local_probe=probe,
        saved_ssh_count=2, saved_ssh_labels=("nas (10.0.0.2)",), ssh_connect_tool_ready=True,
    )
    text = build_runtime_env_text(s)
    assert "local_shell" in text and "shell_exec" in text
    assert "cmd.exe" in text and "Windows" in text
    assert "ssh_list_saved" in text and "ssh_connect" in text


def test_ssh_connected_shows_profile_and_omits_no_session_text():
    s = ExecutionSurfaces(
        bridge_online=True, ssh_session_id="ssh-42",
        ssh_profile_text="[目标机环境] 发行版: Ubuntu 22.04.3 LTS",
    )
    text = build_runtime_env_text(s)
    assert "ssh-42" in text and "Ubuntu 22.04.3 LTS" in text
    assert NO_SESSION_TEXT not in text


def test_mcp_summary_and_warnings_surfaced():
    s = ExecutionSurfaces(
        mcp_plugins=("github",), mcp_tool_count=12,
        mcp_warnings=("插件 other 工具发现失败，本次未载入",),
    )
    text = build_runtime_env_text(s)
    assert "github" in text and "12" in text
    assert "未载入" in text


def test_format_local_probe_handles_empty():
    assert format_local_probe({}) == ""


def test_prompt_sections_insert_runtime_env_and_manifest_consistent():
    req = _req()
    rt = build_runtime_env_text(ExecutionSurfaces())
    prompt, manifest = build_system_prompt_sections(
        req, "", False, runtime_env_text=rt,
    )
    assert "[运行环境]" in prompt and "[目标机环境]" not in prompt
    keys = [m["key"] for m in manifest]
    assert "runtime_env" in keys
    entry = next(m for m in manifest if m["key"] == "runtime_env")
    assert prompt[entry["start"]:entry["end"]] == rt
    meta = build_context_meta(
        rt, role="system", round_no=1, sys_full=prompt, manifest=manifest,
    )
    assert meta["kind"] == "runtime-context"
    assert meta["origin"] == "agent/runtime_env.py"


def test_conversation_task_skips_runtime_env():
    prompt, manifest = build_system_prompt_sections(
        _req(task="你好"), "", True, runtime_env_text="[运行环境] 测试",
    )
    assert "[运行环境]" not in prompt
    assert all(m["key"] != "runtime_env" for m in manifest)


class _FakeBridge:
    def __init__(self, online=True, conns=None, probe=None):
        self._online = online
        self._conns = conns or []
        self._probe = probe or {"platform_label": "Windows", "shell_label": "cmd.exe"}

    def is_available(self):
        return self._online

    async def list_connections(self, timeout=2.0):
        return self._conns

    async def local_probe(self, timeout=2.0):
        return self._probe


@pytest.mark.asyncio
async def test_collect_surfaces_local_enabled_only_when_probe_ok():
    bridge = _FakeBridge(conns=[{"id": "c1", "name": "dev", "host": "example.com"}])
    s = await collect_execution_surfaces("", "", [], [], local_shell_enabled=True, bridge=bridge)
    assert s.local_exec_ready is True and s.saved_ssh_count == 1
    s_off = await collect_execution_surfaces("", "", [], [], local_shell_enabled=False, bridge=bridge)
    assert s_off.local_exec_ready is False


@pytest.mark.asyncio
async def test_setup_profile_drops_no_session_text_and_keeps_blocks(monkeypatch):
    from agent.memory import blocks as mb

    async def fake_render(session_id, budget):
        return "[画像] 偏好简洁"

    monkeypatch.setattr(mb, "render_for_context", fake_render)
    profile_text, rt, surfaces = await setup_profile_and_runtime(
        _req(ssh_session_id=""), False, True, {"blocks_budget_tokens": 100},
        [], [], bridge=_FakeBridge(),
    )
    assert profile_text == "[画像] 偏好简洁"
    assert NO_SESSION_TEXT not in rt and "[运行环境]" in rt
    assert surfaces.local_exec_ready is False  # 默认 local_shell_enabled=False

    p2, rt2, _s = await setup_profile_and_runtime(
        _req(ssh_session_id=""), True, True, {"blocks_budget_tokens": 100}, [], [],
    )
    assert p2 == "" and rt2 == ""
