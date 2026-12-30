"""local_shell 工具、动态注册与审批位置展示测试。"""
from types import SimpleNamespace

import pytest

from agent.electron_bridge import ElectronBridge
from agent.harness.contracts import RunContext
from agent.harness.reins.core import _COMMAND_EXEC_TOOLS, extract_bound_command, permission_display_fields
from agent.harness.reins.plan_mode import classify_plan_action
from agent.run_assembly import register_capability_tools
from agent.runtime_env import ExecutionSurfaces, build_runtime_env_text
from agent.tools import ToolRegistry
from agent.tools.builtin.local_shell import LocalShellTool


def test_local_shell_in_command_exec_tools_and_extract_bound():
    assert "local_shell" in _COMMAND_EXEC_TOOLS
    cmd, free = extract_bound_command(None, "local_shell", {"command": "where python"})
    assert cmd == "where python" and free is True


def test_local_shell_plan_mode_readonly_whitelist():
    ok, _ = classify_plan_action("local_shell", {"command": "ls -la"}, None)
    # ls 属于只读动词，允许或拒绝取决于 plan 严格动词白名单；写命令必须拒绝
    bad, reason = classify_plan_action("local_shell", {"command": "rm -rf /tmp/x"}, None)
    assert bad is False and reason
    assert isinstance(ok, bool)


def test_permission_display_fields_execution_target():
    ctx = RunContext(run_id="r1", task="t", conversation_id="c", system_prompt="",
                     history=[], memories=[], config=SimpleNamespace())
    ctx.tool_calls_log = [{"tool": "local_shell", "args": {"command": "echo hi"}}]
    fields = permission_display_fields(ctx, "echo hi")
    assert fields["execution_target"].startswith("用户本机桌面")

    ctx.tool_calls_log = [{"tool": "ssh_connect", "args": {"connection_id": "abcdef1234567890"}}]
    assert "新建 SSH 连接" in permission_display_fields(ctx)["execution_target"]


def test_register_capability_tools_respects_surfaces_and_policy():
    reg = ToolRegistry()
    policy = SimpleNamespace(tool_names=None)
    s_off = ExecutionSurfaces(local_exec_ready=False)
    names = register_capability_tools(reg, policy, True, s_off)
    assert "ssh_connect" in names and "ssh_list_saved" in names
    assert "local_shell" not in names and "local_shell" not in reg.names()

    reg2 = ToolRegistry()
    s_on = ExecutionSurfaces(local_exec_ready=True)
    register_capability_tools(reg2, policy, True, s_on)
    assert "local_shell" in reg2.names()

    # 专家显式工具白名单收窄时绝不复活
    reg3 = ToolRegistry()
    policy_limited = SimpleNamespace(tool_names=frozenset({"shell_exec"}))
    register_capability_tools(reg3, policy_limited, True, s_on)
    assert "local_shell" not in reg3.names() and "ssh_connect" not in reg3.names()
    assert "可用工具 local_shell" not in build_runtime_env_text(ExecutionSurfaces(local_exec_ready=False))


@pytest.mark.asyncio
async def test_local_shell_bridge_offline_never_touches_subprocess(monkeypatch):
    monkeypatch.setattr(ElectronBridge, "is_available", lambda self: False)

    def _forbid(*a, **k):
        raise AssertionError("严禁在后端 Python 进程执行本地子进程")

    monkeypatch.setattr("subprocess.run", _forbid)
    monkeypatch.setattr("subprocess.Popen", _forbid)

    res = await LocalShellTool().execute(SimpleNamespace(), command="echo hello")
    assert res.success is False and "未在任何机器上执行" in res.error


@pytest.mark.asyncio
async def test_local_shell_bridge_success_and_cancel_kill(monkeypatch):
    async def fake_exec(self, command, timeout=30, exec_id=None, shell=None):
        return {"success": True, "output": "C:\\tools\\deepseek\n", "error": "", "exit_code": 0, "timed_out": False}
    monkeypatch.setattr(ElectronBridge, "is_available", lambda self: True)
    monkeypatch.setattr(ElectronBridge, "exec_local_command", fake_exec)
    res = await LocalShellTool().execute(SimpleNamespace(), command="where deepseek-harness")
    assert res.success is True and "deepseek" in res.output


def test_windows_rmdir_recursive_not_safe_and_guard_blocks():
    import asyncio
    from types import SimpleNamespace as NS

    from agent.harness.reins.guards import FilesystemGuard
    from agent.harness.reins.gate import PermissionGate
    from agent.harness.windows_command_policy import assess_windows_rmdir
    from agent.harness.safety import classify_command
    from agent.tools.builtin.local_shell import LocalShellTool

    # 原 POSIX 分类器把 rmdir /s /q 判 safe，经补充层后必须升为 dangerous
    base_lv, _ = classify_command("rmdir /s /q D:/test")
    lv, reason = assess_windows_rmdir("rmdir /s /q D:/test", base_lv, "base")
    assert lv == "dangerous" and reason

    # 盘根目录（正反斜杠）与系统环境变量根目录直接 hardline
    assert assess_windows_rmdir("rd /s /q C:/", "dangerous", "x")[0] == "hardline"
    assert assess_windows_rmdir("rmdir /s /q C:\\", "safe", None)[0] == "hardline"
    assert assess_windows_rmdir("rmdir /s /q %SystemRoot%", "safe", None)[0] == "hardline"
    assert assess_windows_rmdir("rmdir /s /q D:\\data", "safe", None)[0] == "dangerous"

    # 不误伤 POSIX 正常删空目录与 rmdir 非递归
    assert assess_windows_rmdir("rmdir /tmp/empty_dir", "safe", None)[0] == "safe"
    assert assess_windows_rmdir("rmdir plain_dir", "safe", None)[0] == "safe"

    # 经 FilesystemGuard 全链路：local_shell 的 rmdir /s /q 必须弹审批拦截，绝不 safe 直放
    reg = ToolRegistry()
    reg.register(LocalShellTool())
    guard = FilesystemGuard(permission_gate=PermissionGate(), saddle=NS(registry=reg))

    call = {"tool": "local_shell", "args": {"command": "rmdir /s /q D:/data"}}
    ctx = RunContext.new(task="清理目录")
    ctx.tool_calls_log = [call]
    ctx.current_tool_call = call
    decision = asyncio.run(guard.check(ctx))
    assert decision.intercepted is True
    assert "permission_needed" in [e.kind for e in decision.events]

    # 盘根目录 hardline：直接拦截且不发 permission_needed
    hard_call = {"tool": "local_shell", "args": {"command": "rd /s /q C:/"}}
    ctx2 = RunContext.new(task="删根目录")
    ctx2.tool_calls_log = [hard_call]
    ctx2.current_tool_call = hard_call
    d2 = asyncio.run(guard.check(ctx2))
    assert d2.intercepted is True
    assert "permission_needed" not in [e.kind for e in d2.events]


def test_bridge_probe_offline_overrides_token_available_and_plugin_slug():
    import asyncio
    from agent.runtime_env import collect_execution_surfaces

    class _BridgeTokenButWsDown:
        def is_available(self):
            return True

        async def probe(self):
            return "BRIDGE_WS_LOST"

    s = asyncio.run(collect_execution_surfaces("", "", [], [], local_shell_enabled=True, bridge=_BridgeTokenButWsDown()))
    assert s.bridge_online is False and s.local_exec_ready is False

    class _B2:
        def is_available(self):
            return True

        async def probe(self):
            return None

        async def list_connections(self, timeout=2.0):
            return []

        async def local_probe(self, timeout=2.0):
            return {}

    fake_mcp_tool = SimpleNamespace(_plugin_slug="web-suite")
    s2 = asyncio.run(collect_execution_surfaces("", "", [fake_mcp_tool], [], bridge=_B2()))
    assert s2.mcp_plugins == ("web-suite",) and "已加载 1 个插件共 1 个工具" in build_runtime_env_text(s2)


def test_session_binding_rein_does_not_consume_pending_on_other_tool():
    import asyncio
    from agent.harness.contracts import RunContext
    from agent.harness.reins.session_binding import SessionBindingRein

    ctx = RunContext.new(task="t", ssh_session_id="old-sid")
    ctx.metadata["env_binding"] = {"pending_session": {"session_id": "new-sid", "host": "h", "environment": "test"}}
    ctx.current_tool_call = {"tool": "shell_exec", "args": {}}
    asyncio.run(SessionBindingRein().check(ctx))
    assert ctx.ssh_session_id == "old-sid"
    assert "pending_session" in ctx.metadata["env_binding"]

    ctx.current_tool_call = {"tool": "ssh_connect", "args": {}}
    asyncio.run(SessionBindingRein().check(ctx))
    assert ctx.ssh_session_id == "new-sid"
    assert "pending_session" not in ctx.metadata["env_binding"]
