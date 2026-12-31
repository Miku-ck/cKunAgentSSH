"""多主机只读扇出的 host_session_map 生产接线（T1）。

背景：parallel_fanout 只有在 ctx.metadata["host_session_map"] 里拿到「主机 → 已在线
SSH 会话」映射时才按主机派单；此前只有测试注入，生产恒退化为当前单会话维度扇出。
做法：仅当交互式 run 开启意图引导且任务文本涉及 ≥2 台主机时，向 Electron 桥接询问
当前在线会话（只读清单 host / name / sessionId），组装 map；桥接不可用、旧版主进程
无该 op、超时或异常一律降级为空 map（不阻断 run）。绝不自动 ssh_connect 建连，也不把
未绑定主机冒用当前会话。
"""
from __future__ import annotations

import logging
from typing import Any

from agent.intent_router import estimate_host_count

logger = logging.getLogger(__name__)

# 本地 WS 桥接往返量级为毫秒；1.5s 超时只兜住桥接卡死，不能拖慢交互 run 首字
_HOST_MAP_TIMEOUT_S = 1.5


async def collect_host_session_map(
    task_text: str,
    ssh_session_id: str = "",
    *,
    enable_intention_guide: bool = True,
    bridge: Any = None,
) -> dict[str, str]:
    """返回 host -> ssh_session_id 映射；不满足触发条件或桥接失败时返回 {}。"""
    if not enable_intention_guide:
        return {}
    if estimate_host_count(task_text, ssh_session_id) < 2:
        return {}
    if bridge is None:
        from agent.electron_bridge import ElectronBridge
        bridge = ElectronBridge()
    try:
        if not bridge.is_available():
            return {}
        sessions = await bridge.list_sessions(timeout=_HOST_MAP_TIMEOUT_S)
    except Exception as e:  # 桥接异常只降级为单会话扇出，不阻断 run
        logger.debug("采集在线 SSH 会话映射失败（降级为空）: %s", e)
        return {}
    out: dict[str, str] = {}
    for item in sessions or []:
        if not isinstance(item, dict):
            continue
        host = str(item.get("host") or "").strip()
        sid = str(item.get("sessionId") or "").strip()
        if host and sid:
            out.setdefault(host, sid)
    return out
