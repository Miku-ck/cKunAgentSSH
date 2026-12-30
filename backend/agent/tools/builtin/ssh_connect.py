"""主动查看并连接已保存 SSH 配置 — ssh_list_saved / ssh_connect。

与 shell_exec 的边界：
- shell_exec 只消费「当前已绑定的 ssh_session_id」，无会话时继续 fail-closed；
- 本模块提供「无会话时经用户批准主动建连」的受控入口，连接发生在 Electron 主进程
  （复用 Bridge ssh_connect / list_connections，凭据不离开主进程）；
- 建连成功后由 SessionBindingRein 在 POST_TOOL_CALL 把 RunContext.ssh_session_id
  切到新会话，后续 shell_exec / ops_* / file_* 自然落到新目标机；
- 同一对话后续追问若未显式指定新 ssh_session_id，自动沿用本会话刚建立的 SSH 会话
  （校验仍存活；Bridge 侧 S0-06 保证桥接只能关闭它自己建的会话）。
"""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace
from typing import Any

from agent.tools import BaseTool, ToolMeta, ToolResult

logger = logging.getLogger(__name__)

_MAX_LIST = 50
# 对话级沿用桥接会话的有效期（秒）：过期只代表不再自动沿用，会话本身由主进程回收
_CONV_SESSION_TTL_S = 30 * 60
_CONV_CACHE_MAX = 50

# conversation_id -> (session_id, expire_monotonic, info_dict)
_CONV_SESSIONS: dict[str, tuple[float, str, dict[str, str]]] = {}
# 由本模块 ssh_connect 建立的桥接会话集合（仅这些允许在替换时主动断开）
_BRIDGE_OWNED: set[str] = set()


def _bridge():
    from agent.electron_bridge import ElectronBridge
    return ElectronBridge()


def _safe_conn_info(c: dict[str, Any]) -> dict[str, str]:
    """显式字段白名单投影，绝不带口令/私钥/passphrase。"""
    return {
        "id": str(c.get("id") or ""),
        "name": str(c.get("name") or ""),
        "host": str(c.get("host") or ""),
        "port": str(c.get("port") or ""),
        "username": str(c.get("username") or ""),
        "environment": str(c.get("environment") or "test"),
    }


def _remember_conversation_session(conversation_id: str, session_id: str, info: dict[str, str]) -> None:
    if not conversation_id or not session_id:
        return
    old = _CONV_SESSIONS.get(conversation_id)
    if old and old[1] != session_id and old[1] in _BRIDGE_OWNED:
        _BRIDGE_OWNED.discard(old[1])
        # 同对话切到新机器时顺手释放本模块早先建的旧会话（忽略失败：可能已被用户关掉）
        try:
            import asyncio
            asyncio.get_running_loop().create_task(_safe_disconnect(old[1]))
        except RuntimeError:
            logger.debug("无运行中事件循环，跳过旧桥接会话主动断开（交由主进程回收）")
    now = time.monotonic()
    for k in [k for k, (exp, _, _) in _CONV_SESSIONS.items() if exp <= now]:
        _CONV_SESSIONS.pop(k, None)
    while len(_CONV_SESSIONS) >= _CONV_CACHE_MAX:
        oldest_key = min(_CONV_SESSIONS, key=lambda k: _CONV_SESSIONS[k][0])
        _CONV_SESSIONS.pop(oldest_key, None)
    _CONV_SESSIONS[conversation_id] = (now + _CONV_SESSION_TTL_S, session_id, dict(info))


async def _safe_disconnect(session_id: str) -> None:
    try:
        await _bridge().disconnect_ssh(session_id, timeout=5.0)
    except Exception as e:
        logger.debug("桥接会话断开失败（忽略，主进程兜底回收）sid=%s: %s", session_id[:12], e)


async def resolve_conversation_session(
    conversation_id: str,
    explicit_ssh_session_id: str,
    bridge: Any = None,
) -> str:
    """返回本次 run 实际应绑定的 ssh_session_id（显式传入优先，否则试沿用上轮桥接会话）。"""
    explicit = (explicit_ssh_session_id or "").strip()
    if explicit:
        return explicit
    cached = _CONV_SESSIONS.get(conversation_id or "")
    if not cached:
        return ""
    exp, sid, _info = cached
    if exp <= time.monotonic():
        _CONV_SESSIONS.pop(conversation_id, None)
        return ""
    b = bridge or _bridge()
    if not b.is_available():
        return ""
    try:
        info = await b.session_info(sid, timeout=2.0)
    except Exception:
        info = {}
    if isinstance(info, dict) and info.get("connectionId"):
        return sid
    _CONV_SESSIONS.pop(conversation_id, None)
    _BRIDGE_OWNED.discard(sid)
    return ""


class SshListSavedTool(BaseTool):
    name = "ssh_list_saved"
    description = (
        "列出用户在客户端已保存的 SSH 主机连接配置（只读，不含密码/密钥，返回连接 ID、名称、"
        "用户名、地址、端口和环境标签）。当用户要操作远程服务器但当前未连接 SSH 会话时，"
        "先用本工具查找目标主机的 connection_id，再用 ssh_connect 请求用户批准后连接。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "keyword": {"type": "string", "description": "可选过滤关键词（匹配名称、host 或用户名）"},
        },
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="safe", reversible=True, idempotent=True, timeout=15.0)

    async def execute(self, context, keyword: str = "", **kwargs) -> ToolResult:
        bridge = _bridge()
        if not bridge.is_available():
            return ToolResult(False, "", "Electron Bridge 未就绪，暂时无法读取已保存的主机连接。")
        try:
            conns = await bridge.list_connections(timeout=10.0)
        except Exception as e:
            logger.warning("ssh_list_saved 查询失败: %s", e)
            return ToolResult(False, "", f"读取已保存连接失败：{e}")
        kw = (keyword or "").strip().lower()
        rows = [_safe_conn_info(c) for c in conns if isinstance(c, dict)]
        if kw:
            rows = [r for r in rows if kw in f"{r['name']} {r['host']} {r['username']}".lower()]
        rows = rows[:_MAX_LIST]
        if not rows:
            return ToolResult(True, "没有找到匹配的已保存 SSH 连接配置（可在客户端「连接」面板先新增连接）。")
        lines = [f"共找到 {len(rows)} 个已保存 SSH 连接（调用 ssh_connect 传 connection_id 建连）："]
        for r in rows:
            lines.append(
                f"- id={r['id']} | 名称={r['name']} | 目标={r['username']}@{r['host']}:{r['port']} "
                f"| 环境={r['environment']}"
            )
        return ToolResult(True, "\n".join(lines))


class SshConnectTool(BaseTool):
    name = "ssh_connect"
    description = (
        "按已保存连接的 connection_id 建立一条新的 SSH 会话（需用户批准）。"
        "建连成功后，本次运行后续的 shell_exec、sys_overview、file_read 等运维工具会自动"
        "切换到这台新主机执行，并自动探测目标机系统环境。connection_id 先用 ssh_list_saved 获取。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "connection_id": {"type": "string", "description": "ssh_list_saved 返回的连接配置 id"},
        },
        "required": ["connection_id"],
        "additionalProperties": False,
    }
    meta = ToolMeta(risk_level="moderate", reversible=False, idempotent=False, timeout=75.0)

    async def execute(self, context, connection_id: str = "", **kwargs) -> ToolResult:
        cid = (connection_id or "").strip()
        if not cid:
            return ToolResult(False, "", "缺少 connection_id 参数，请先调用 ssh_list_saved 获取。")
        bridge = _bridge()
        if not bridge.is_available():
            return ToolResult(False, "", "Electron Bridge 未就绪，无法建立 SSH 连接。")
        try:
            conns = await bridge.list_connections(timeout=10.0)
        except Exception as e:
            return ToolResult(False, "", f"读取连接配置失败：{e}")
        match = next(
            (_safe_conn_info(c) for c in conns if isinstance(c, dict) and str(c.get("id") or "") == cid),
            None,
        )
        if not match:
            return ToolResult(False, "", f"未找到 id={cid} 的连接配置，请调用 ssh_list_saved 核对可用连接。")

        try:
            res = await bridge.connect_ssh(cid, timeout=45.0)
        except Exception as e:
            logger.warning("ssh_connect 建连失败 cid=%s: %s", cid[:12], e)
            return ToolResult(False, "", f"连接 {match['name'] or match['host']} 失败：{e}")
        sid = str((res or {}).get("sessionId") or "")
        if not sid:
            return ToolResult(False, "", "连接已发起但未返回会话 ID（可能未成功建立）。")

        _BRIDGE_OWNED.add(sid)
        info = {**match, "session_id": sid}
        _remember_conversation_session(getattr(context, "conversation_id", "") or "", sid, info)

        from agent.host_profile import refresh_host_profile
        probe_ctx = SimpleNamespace(ssh_session_id=sid)
        profile_text = await refresh_host_profile(probe_ctx)

        env_binding = getattr(context, "env_binding", None)
        if isinstance(env_binding, dict):
            env_binding["pending_session"] = {
                "session_id": sid, "host": match["host"], "name": match["name"],
                "environment": match["environment"], "connection_id": cid,
            }

        target_desc = f"{match['name'] or match['host']}（{match['username']}@{match['host']}:{match['port']}）"
        out = (
            f"已成功连接 SSH 主机 {target_desc}，新会话 ID={sid}。\n"
            f"{profile_text}\n"
            "后续本 run 内调用 shell_exec、sys_overview、file_read 等工具都将作用于这台主机，"
            "可直接执行所需命令（环境标签："
            + ("生产环境 prod" if match["environment"] == "prod" else "测试环境 test")
            + "）。"
        )
        return ToolResult(True, out, priority="high")
