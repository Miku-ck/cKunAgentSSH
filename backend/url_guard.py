"""URL 安全守卫（SSRF 防护）—— 知识库抓取入口用。

刻意**不 import** agent/tools/builtin/web_tools.py：依赖方向是 agent.tools → knowledge，
反向 import 会成环。手法规照 web_tools._is_safe_ip / _resolve_public_destination：
协议白名单 → DNS 解析（放线程池）→ 公网可路由判定 → 逐跳复核。

关键口径：**先校验、再连接**。跟随重定向必须自己做（netconfig.new_client 刻意保持
follow_redirects=False），交给 httpx 内部跟完再验落地地址，复核就形同虚设。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Awaitable, Callable, Optional
from urllib.parse import urljoin, urlparse

from netconfig import redact_urls_in_text

logger = logging.getLogger(__name__)

# 重定向跳数上限。web_tools 里写死三处 5，搜索腿再接一条链就得共用同一个数 ——
# 这里同理：上限只该有一个数，改的时候两边一起改。
MAX_REDIRECTS = 5

_ALLOWED_SCHEMES = ("http", "https")

# CPython `is_global` 表未覆盖、但可路由到内网的地址段：
# - 100.64.0.0/10 (CGNAT)：运营商级 NAT，可达内网设备，is_private 恒为 False
# - 192.0.0.0/29 / 192.0.0.170/31：IETF 协议分配 / AS112-VS
# - 198.18.0.0/15：网络基准测试（部分云内网使用）
# - 2001::/32 (Teredo) / 2002::/16 (6to4) / 64:ff9b::/96 (NAT64)：
#   已废弃的 IPv6 过渡机制，可内嵌任意 IPv4（含内网地址）
_EXTRA_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in (
        "100.64.0.0/10",
        "192.0.0.0/29",
        "192.0.0.170/31",
        "198.18.0.0/15",
        "2001::/32",
        "2002::/16",
        "64:ff9b::/96",
    )
)


class UnsafeUrlError(Exception):
    """目标不是公网可路由地址 / 协议不允许 / 跳数超限 —— 调用方转 400。"""


def is_public_ip(ip: str) -> tuple[bool, str]:
    """IP 是否公网可路由，返回 (放行, 拒绝原因)。

    只放行 is_global：private / loopback / link-local / multicast / reserved /
    unspecified 一律拒；再叠加显式封锁表；IPv6-mapped IPv4 拆回内嵌 IPv4 复判
    （否则 ::ffff:127.0.0.1 能绕过）。
    """
    try:
        ip_obj = ipaddress.ip_address(ip)
    except ValueError:
        return False, f"无效的 IP 地址: {ip}"
    if isinstance(ip_obj, ipaddress.IPv6Address):
        mapped = ip_obj.ipv4_mapped
        if mapped is not None:
            return is_public_ip(str(mapped))
    if not ip_obj.is_global:
        return False, f"拒绝访问内网/保留/多播地址: {ip}"
    for net in _EXTRA_BLOCKED_NETWORKS:
        if ip_obj.version == net.version and ip_obj in net:
            return False, f"拒绝访问特殊用途地址: {ip}"
    return True, ""


async def assert_safe_url(url: str) -> str:
    """校验单个 URL，通过则返回解析出的 IP；否则抛 UnsafeUrlError。

    DNS 走 asyncio.to_thread：socket.gethostbyname 是同步查询，放事件循环上会卡住
    整个后端（其余请求与 SSE 流一起停摆）。
    """
    parsed = urlparse(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise UnsafeUrlError(f"不允许的协议: {parsed.scheme or '(空)'}")
    hostname = parsed.hostname
    if not hostname:
        raise UnsafeUrlError("无效的 URL（缺少主机名）")
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        ip = str(literal)          # 字面量 IP 不必过 DNS，结论也更准
    else:
        try:
            ip = await asyncio.to_thread(socket.gethostbyname, hostname)
        except socket.gaierror as e:
            raise UnsafeUrlError(f"DNS 解析失败: {hostname}") from e
    ok, reason = is_public_ip(ip)
    if not ok:
        # 报错文案里带 URL 方便排查，但必须过 redact：URL 可能带 user:pass@
        raise UnsafeUrlError(f"{reason}（{redact_urls_in_text(url)}）")
    return ip


async def follow_redirects(
    start_url: str,
    fetch_location: Callable[[str], Awaitable[Optional[str]]],
) -> str:
    """逐跳跟随重定向并复核每一跳，返回最终 URL。

    fetch_location(url) 返回该 URL 的 Location（没有重定向则返回 None / 空串）——
    校验与取 Location 的顺序由这里钉死：**只有已经通过校验的 URL 才会被 fetch**。
    超过 MAX_REDIRECTS 跳直接抛 UnsafeUrlError，不返回半路 URL。
    """
    current = start_url
    await assert_safe_url(current)
    for _ in range(MAX_REDIRECTS + 1):
        location = await fetch_location(current)
        if not location:
            return current
        nxt = urljoin(current, location.strip())   # 先折叠再校验：校验对象必须等于实际请求对象
        await assert_safe_url(nxt)
        current = nxt
    raise UnsafeUrlError(f"重定向次数超过 {MAX_REDIRECTS} 次上限")
