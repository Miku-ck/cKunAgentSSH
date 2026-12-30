"""运行环境执行面汇总 — 取代「无 SSH 会话 = 没有一切环境」的单一口径。

区分三件事：
1. 执行面（本模块）：当前有哪些真实可用的执行落点（已连 SSH、用户本机 local_shell、
   可主动建连的已保存 SSH、MCP 插件、不依赖 SSH 的 web/知识库工具）；
2. 目标机画像（agent/host_profile.py）：某一台已确定的 SSH 目标机的 OS/包管理器事实；
3. 工具清单（tool_registry）：模型真正能调的工具（不可用的本机/SSH 工具不塞进描述里谎称可用）。

本模块只生成给模型看的 [运行环境] 提示段文本（``kind="runtime-context"``），
不放宽任何执行权限；探测全部短超时且失败降级为「未知/未开启」，绝不阻塞 run。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from agent.host_profile import NO_SESSION_TEXT

logger = logging.getLogger(__name__)

_MAX_SEG_CHARS = 240
_MAX_TEXT_CHARS = 1100


def _clip(text: str, limit: int = _MAX_SEG_CHARS) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= limit else t[: limit - 3] + "..."


@dataclass(frozen=True)
class ExecutionSurfaces:
    """一次 run 开始时的执行面快照（只读事实，非授权凭证）。"""

    bridge_online: bool = False
    ssh_session_id: str = ""
    ssh_profile_text: str = ""
    local_exec_ready: bool = False
    local_probe: dict[str, str] = field(default_factory=dict)
    saved_ssh_count: int = 0
    saved_ssh_labels: tuple[str, ...] = ()
    mcp_plugins: tuple[str, ...] = ()
    mcp_tool_count: int = 0
    mcp_warnings: tuple[str, ...] = ()
    ssh_connect_tool_ready: bool = False


def format_local_probe(probe: dict[str, str]) -> str:
    """把 Bridge local_probe 结果压成一行可读本机事实（空则空串）。"""
    if not probe:
        return ""
    plat = _clip(probe.get("platform_label") or probe.get("platform") or "", 60)
    rel = _clip(probe.get("release") or "", 60)
    shell = _clip(probe.get("shell_label") or probe.get("shell") or "", 30)
    cwd = _clip(probe.get("default_cwd") or "", 80)
    parts = [p for p in (f"{plat} {rel}".strip(), f"shell: {shell}" if shell else "", f"默认目录: {cwd}" if cwd else "") if p]
    return "; ".join(parts)


def build_runtime_env_text(s: ExecutionSurfaces) -> str:
    """生成 [运行环境] 提示段（纯函数，供 prompt_builder 与单测直接调用）。"""
    lines: list[str] = ["[运行环境]"]
    if s.ssh_session_id:
        prof = s.ssh_profile_text if s.ssh_profile_text and s.ssh_profile_text != NO_SESSION_TEXT else ""
        detail = f"，目标机画像：{_clip(prof)}" if prof else ""
        lines.append(
            f"- 当前执行会话：已连接 SSH 会话 {s.ssh_session_id}{detail}。"
            "内置 shell_exec、ops_*、file_* 工具默认作用于该 SSH 目标机。"
        )
    else:
        lines.append(
            "- SSH 目标机：未连接 SSH 会话。内置 shell_exec、ops_*、file_* 仅在 SSH 会话内执行，"
            "此时调用会被 fail-closed 拒绝（也不会在后端服务器本机执行）。"
            "若用户要求操作远程服务器，先确认是否有已保存连接可建连，或请用户先在界面建立 SSH 连接。"
        )

    if s.local_exec_ready:
        facts = format_local_probe(s.local_probe)
        lines.append(
            f"- 用户本机命令通道：可用工具 local_shell（在用户面前的电脑执行，非 SSH 远端；{facts}）。"
            "用户说「本机」「这台电脑」「我这里」且指其电脑时优先用 local_shell，不要用 shell_exec。"
        )
    else:
        lines.append(
            "- 用户本机命令通道：未开启或不可用（当前无 local_shell 工具）。"
            "若用户询问的是用户自己电脑上的文件/软件而非 SSH 服务器，且无法经其他工具回答，"
            "请直接说明当前没有本机命令执行通道，不要拿 shell_exec 试错。"
        )

    if s.saved_ssh_count > 0:
        preview = "、".join(s.saved_ssh_labels[:5])
        extra = f"（如：{preview}）" if preview else ""
        if s.ssh_connect_tool_ready:
            lines.append(
                f"- 已保存 SSH 连接：共 {s.saved_ssh_count} 个配置{extra}。可用 ssh_list_saved 查看，"
                "经用户批准后用 ssh_connect 连接；建连成功后 shell_exec 等会自动切到新会话。"
            )
        else:
            lines.append(f"- 已保存 SSH 连接：共 {s.saved_ssh_count} 个配置{extra}（本次工具集未开启主动建连工具）。")
    elif not s.bridge_online:
        lines.append("- Electron Bridge：不在线（SSH 建连与本机执行通道均不可用）。")

    if s.mcp_tool_count > 0 or s.mcp_plugins:
        plug = "、".join(s.mcp_plugins[:8]) or "已授权插件"
        lines.append(
            f"- MCP 插件工具：已加载 {len(s.mcp_plugins)} 个插件共 {s.mcp_tool_count} 个工具（{plug}）；"
            "插件工具可直接调用，不依赖 SSH 会话。"
        )
    if s.mcp_warnings:
        lines.append(
            f"- 插件载入异常：{len(s.mcp_warnings)} 项插件工具发现失败未载入（{_clip(s.mcp_warnings[0], 100)}）。"
            "若用户问及相关插件能力，如实说明该插件本次未载入，不要假装已调用。"
        )

    lines.append(
        "- 不依赖 SSH 的工具：web_search、web_fetch、knowledge_search、knowledge_answer、"
        "memory_search 等可直接使用（若在本次工具列表中）。"
    )
    text = "\n".join(lines)
    return text if len(text) <= _MAX_TEXT_CHARS else text[: _MAX_TEXT_CHARS - 3] + "..."


async def collect_execution_surfaces(
    ssh_session_id: str,
    ssh_profile_text: str,
    plugin_tools: list[Any],
    plugin_warnings: list[str],
    *,
    local_shell_enabled: bool = False,
    ssh_connect_tool_ready: bool = True,
    bridge: Any = None,
) -> ExecutionSurfaces:
    """采集 Bridge 在线状态、本机画像与已保存 SSH 数量（全程短超时，异常降级不抛出）。"""
    if bridge is None:
        from agent.electron_bridge import ElectronBridge
        bridge = ElectronBridge()
    # is_available() 只看 token 是否注入；probe() 才真正检查 WS 反向通道是否已连上（≤1s 预算）
    online = bool(bridge.is_available())
    if online and callable(getattr(bridge, "probe", None)):
        try:
            online = await bridge.probe() is None
        except Exception as e:
            logger.debug("Bridge probe 异常按离线处理（不影响 run）: %s", e)
            online = False
    local_probe: dict[str, str] = {}
    saved_count = 0
    labels: list[str] = []
    if online:
        results = await asyncio.gather(
            bridge.list_connections(timeout=2.0),
            bridge.local_probe(timeout=2.0) if local_shell_enabled else asyncio.sleep(0, result={}),
            return_exceptions=True,
        )
        conns, lp = results
        if isinstance(conns, list):
            saved_count = len(conns)
            labels = [
                _clip(f"{c.get('name') or ''} ({c.get('host') or ''})", 50)
                for c in conns[:5] if isinstance(c, dict)
            ]
        elif isinstance(conns, Exception):
            logger.debug("读取已保存 SSH 连接失败（降级为 0）: %s", conns)
        if isinstance(lp, dict):
            local_probe = {str(k): str(v) for k, v in lp.items() if v is not None}
        elif isinstance(lp, Exception):
            logger.debug("本机环境探测失败（local_shell 不可用）: %s", lp)

    plugins: list[str] = []
    for t in plugin_tools:
        # McpTool 内部把插件 slug 存为 _plugin_slug（见其 __init__）；其余兼容路径作兜底
        slug = str(getattr(t, "_plugin_slug", "") or "")
        if not slug:
            p = getattr(t, "plugin", None)
            slug = str(p.get("slug") or "") if isinstance(p, dict) else str(getattr(p, "slug", "") or "")
        if slug and slug not in plugins:
            plugins.append(slug)

    ready = bool(online and local_shell_enabled and local_probe)
    return ExecutionSurfaces(
        bridge_online=online,
        ssh_session_id=ssh_session_id,
        ssh_profile_text=ssh_profile_text,
        local_exec_ready=ready,
        local_probe=local_probe,
        saved_ssh_count=saved_count,
        saved_ssh_labels=tuple(labels),
        mcp_plugins=tuple(plugins),
        mcp_tool_count=len(plugin_tools),
        mcp_warnings=tuple(str(w) for w in plugin_warnings[:5]),
        ssh_connect_tool_ready=ssh_connect_tool_ready,
    )


async def setup_profile_and_runtime(
    req: Any,
    is_conversation_task: bool,
    memory_enabled: bool,
    mem_settings: dict[str, Any],
    plugin_tools: list[Any],
    plugin_warnings: list[str],
    *,
    local_shell_enabled: bool = False,
    ssh_connect_tool_ready: bool = True,
    bridge: Any = None,
    ssh_session_id: str | None = None,
) -> tuple[str, str, ExecutionSurfaces]:
    """返回 ``(profile_text, runtime_env_text, surfaces)``，供 routes/agent.py 一次调用收口。

    - 对话型任务：前两段都返回空串（与改造前跳过画像一致），surfaces 为空快照；
    - 有 SSH 会话：保持原有探测 + host-profile 记忆块持久化/合并逻辑；
    - 无 SSH 会话：不再把 NO_SESSION_TEXT 塞进 profile 段与 [运行环境] 重复，
      profile 段只承载记忆画像块（有则给），环境事实统一由 [运行环境] 段准确表达。
    """
    sid = (ssh_session_id if ssh_session_id is not None else req.ssh_session_id) or ""
    if is_conversation_task:
        return "", "", ExecutionSurfaces()

    from agent.harness.contracts import RunContext as _RunContext
    from agent.host_profile import ensure_host_profile, is_known_profile
    from agent.memory import blocks as memory_blocks

    _host_ctx = _RunContext.new(task=req.task or "", ssh_session_id=sid)
    host_profile_text = await ensure_host_profile(_host_ctx)

    _profile_text = ""
    if memory_enabled:
        if sid and is_known_profile(host_profile_text):
            try:
                await memory_blocks.put(
                    memory_blocks.host_key(sid),
                    host_profile_text, updated_by="probe",
                )
                await memory_blocks.prune_host_profiles()
            except Exception as e:
                logger.warning("主机画像块写入/裁剪失败（不影响 run）: %s", e)
        try:
            _profile_text = await memory_blocks.render_for_context(
                sid, mem_settings["blocks_budget_tokens"],
            )
        except Exception as e:
            logger.warning("画像块渲染失败，降级为本轮探测文案: %s", e)

    profile_text = (_profile_text or host_profile_text) if sid else _profile_text
    surfaces = await collect_execution_surfaces(
        sid, host_profile_text, plugin_tools, plugin_warnings,
        local_shell_enabled=local_shell_enabled,
        ssh_connect_tool_ready=ssh_connect_tool_ready,
        bridge=bridge,
    )
    return profile_text, build_runtime_env_text(surfaces), surfaces
