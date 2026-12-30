"""用户本机命令执行工具 — local_shell（在 Electron 桌面端执行，非后端 Python 本机）。

安全口径：
- 只在 Electron Bridge 在线且本机通道已开启时由 run_assembly 动态注册；
- 命令级安全分级复用 safety.classify_command（经 _COMMAND_EXEC_TOOLS 进入 FilesystemGuard）：
  hardline 硬拦截、dangerous/非 safe 走审批卡、safe 只读命令免审；PlanModeGuard 下走只读命令白名单；
- Bridge 不可达 / 超时 / 用户拒绝时直接失败，绝不回退到 Python 后端主机本机 subprocess。
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from agent.tools import BaseTool, ToolMeta, ToolResult
from agent.tools.builtin.ops_common import parse_int_arg

logger = logging.getLogger(__name__)

_ALLOWED_SHELLS = ("", "cmd", "powershell", "sh", "bash", "zsh")


class LocalShellTool(BaseTool):
    name = "local_shell"
    bound_command_is_free_form = True
    description = (
        "在用户自己的电脑（本机桌面系统，具体 OS 与默认 shell 见系统提示 [运行环境]）执行一条命令，"
        "返回输出与退出码。与 shell_exec（远程 SSH 目标机）严格区分：用户说的「本机」「这台电脑」"
        "指用户电脑时用本工具；要操作远程服务器请用 shell_exec 或先 ssh_connect。"
        "命令在用户主目录下以非交互方式运行，超时 1-120 秒（默认 30）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "要在用户本机执行的命令"},
            "timeout": {"type": "integer", "description": "超时秒数（1-120，默认 30）"},
            "shell": {
                "type": "string",
                "enum": list(_ALLOWED_SHELLS[1:]),
                "description": "可选 shell：Windows 默认 cmd（可选 powershell），类 Unix 默认 sh（可选 bash/zsh）",
            },
        },
        "required": ["command"],
        "additionalProperties": False,
    }
    # meta.timeout 标注与最长 120s 命令预算 + 5s 通道余量一致（命令超时本身由 Electron 定时器执行）
    meta = ToolMeta(risk_level="moderate", reversible=False, idempotent=False, timeout=125.0)

    @classmethod
    def bound_command(cls, args: dict) -> str | None:
        cmd = args.get("command") if isinstance(args, dict) else None
        return cmd if isinstance(cmd, str) and cmd.strip() else None

    async def execute(self, context, command: str = "", timeout: int = 30, shell: str = "", **kwargs) -> ToolResult:
        if not isinstance(command, str) or not command.strip():
            return ToolResult(False, "", "缺少有效命令参数 command。")
        sh = (shell or "").strip().lower()
        if sh not in _ALLOWED_SHELLS:
            return ToolResult(False, "", f"不支持的 shell「{shell}」，可选：cmd、powershell、sh、bash、zsh。")
        t_val, err = parse_int_arg(timeout, "timeout", 30)
        if err:
            return ToolResult(False, "", err)
        t_sec = max(1, min(int(t_val), 120))

        from agent.electron_bridge import ElectronBridge
        bridge = ElectronBridge()
        if not bridge.is_available():
            return ToolResult(
                False, "",
                "本机执行通道当前不可用（Electron Bridge 未就绪）。命令未在任何机器上执行；"
                "若你有 SSH 远程会话可改用 shell_exec，或请在桌面客户端确认桥接状态。",
            )

        exec_id = uuid.uuid4().hex
        try:
            res = await bridge.exec_local_command(command, timeout=t_sec, exec_id=exec_id, shell=sh or None)
        except asyncio.CancelledError:
            async def _kill():
                try:
                    await bridge.kill_local_exec(exec_id)
                except Exception as ke:
                    logger.warning("取消后终止本机命令失败 exec=%s: %s", exec_id[:8], ke)
            try:
                await asyncio.shield(_kill())
            except asyncio.CancelledError:
                pass  # 取消信号再次到达时放弃等待远端 kill 回执，原取消异常照常向上抛
            raise
        except Exception as e:
            logger.warning("local_shell Bridge 调用失败: %s", e)
            return ToolResult(
                False, "",
                f"本机命令通道通信失败：{e}。未在后端服务器或任何其他机器上降级执行。",
            )

        out = str(res.get("output") or "")
        err_msg = str(res.get("error") or "")
        exit_code = res.get("exit_code")
        timed_out = bool(res.get("timed_out"))
        full = out
        if err_msg and err_msg not in out:
            full += f"\n{err_msg}"
        ok = bool(res.get("success")) and exit_code == 0 and not timed_out
        if ok:
            return ToolResult(True, full or f"（命令执行成功，无输出，exit_code={exit_code}）")
        short_err = (
            f"本机命令超时（{t_sec}s）已终止进程树" if timed_out
            else (err_msg.splitlines()[0] if err_msg else f"本机命令退出码 {exit_code}")
        )
        return ToolResult(False, full, f"{short_err}（执行位置：用户本机桌面）")
