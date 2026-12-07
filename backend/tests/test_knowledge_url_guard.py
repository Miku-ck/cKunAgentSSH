"""知识库抓取的 SSRF 守卫 —— 先校验、后连接，逐跳复核。

DNS 走桩（`_install_dns`）：本机沙箱可能没有外网解析，而守卫的判定对象是
「hostname 解析出来的 IP」，桩掉的只是解析这一步，协议白名单 / 公网可路由判定 /
逐跳复核全是真代码。字面量 IP 的用例（127.0.0.1 等）连桩都不经过。
"""
import asyncio
import socket

import pytest

import url_guard
from url_guard import MAX_REDIRECTS, UnsafeUrlError, assert_safe_url, follow_redirects

PUB = "93.184.216.34"     # 公网可路由地址（example.com 的真实网段）
DNS = {
    "example.com": PUB,
    "www.example.com": PUB,
    "localhost": "127.0.0.1",
    "internal.test": "10.1.2.3",
}


def _run(coro):
    return asyncio.run(coro)


def _install_dns(monkeypatch):
    class _FakeSocket:
        gaierror = socket.gaierror

        @staticmethod
        def gethostbyname(host):
            if host in DNS:
                return DNS[host]
            raise socket.gaierror(f"no such host: {host}")

    monkeypatch.setattr(url_guard, "socket", _FakeSocket())


# ── 内网 / 保留地址一律拒绝 ─────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/",
    "http://localhost/",
    "http://169.254.169.254/",          # 云元数据
    "http://10.0.0.1/",
    "http://192.168.1.1/",
    "http://172.16.0.1/",
    "http://100.64.0.1/",               # CGNAT：is_global 漏掉的段
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",       # IPv6-mapped 绕过
    "http://internal.test/",
    "http://0.0.0.0/",
])
def test_internal_destinations_are_rejected(monkeypatch, url):
    _install_dns(monkeypatch)
    with pytest.raises(UnsafeUrlError):
        _run(assert_safe_url(url))


def test_public_destination_passes(monkeypatch):
    _install_dns(monkeypatch)
    assert _run(assert_safe_url("https://example.com/docs")) == PUB


def test_dns_failure_is_reported_not_swallowed(monkeypatch):
    _install_dns(monkeypatch)
    with pytest.raises(UnsafeUrlError) as exc:
        _run(assert_safe_url("https://unknown.test/"))
    assert "DNS 解析失败" in str(exc.value)


# ── 协议白名单 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "ftp://example.com/x",
    "file:///etc/passwd",
    "gopher://example.com/",
    "javascript:alert(1)",
    "data:text/html,<b>x</b>",
])
def test_only_http_and_https_are_allowed(monkeypatch, url):
    _install_dns(monkeypatch)
    with pytest.raises(UnsafeUrlError) as exc:
        _run(assert_safe_url(url))
    assert "协议" in str(exc.value)


def test_url_without_hostname_is_rejected(monkeypatch):
    _install_dns(monkeypatch)
    with pytest.raises(UnsafeUrlError) as exc:
        _run(assert_safe_url("http:///only-path"))
    assert "无效的 URL" in str(exc.value)


def test_credentials_are_not_leaked_into_the_error(monkeypatch):
    """报错文案里会带 URL 方便排查，但 URL 可能带 user:pass@ —— 必须先脱敏。"""
    _install_dns(monkeypatch)
    with pytest.raises(UnsafeUrlError) as exc:
        _run(assert_safe_url("http://user:s3cr3t@127.0.0.1/"))
    assert "s3cr3t" not in str(exc.value)


# ── 重定向：逐跳复核 ─────────────────────────────────────────────────────────

def test_final_url_is_returned_when_no_redirect(monkeypatch):
    _install_dns(monkeypatch)
    fetched = []

    async def _fetch(url):
        fetched.append(url)
        return None

    assert _run(follow_redirects("https://example.com/a", _fetch)) == "https://example.com/a"
    assert fetched == ["https://example.com/a"]


def test_redirect_to_internal_host_is_blocked_before_connecting(monkeypatch):
    """Location 由对端决定 —— 指向内网的那一跳必须在校验阶段拦下，压根不请求。"""
    _install_dns(monkeypatch)
    fetched = []

    async def _fetch(url):
        fetched.append(url)
        return "http://169.254.169.254/latest/meta-data/"

    with pytest.raises(UnsafeUrlError):
        _run(follow_redirects("https://example.com/a", _fetch))
    assert fetched == ["https://example.com/a"], "被拦的目标从未被请求过"


def test_relative_location_is_joined_before_validation(monkeypatch):
    """拿 `//127.0.0.1/x` 去查协议只会得到一条与真实目标无关的原因；
    校验对象必须等于实际请求对象。"""
    _install_dns(monkeypatch)
    fetched = []

    async def _fetch(url):
        fetched.append(url)
        return "//127.0.0.1/x"

    with pytest.raises(UnsafeUrlError) as exc:
        _run(follow_redirects("https://example.com/a", _fetch))
    assert "127.0.0.1" in str(exc.value)
    assert fetched == ["https://example.com/a"]


def test_same_site_relative_redirect_is_followed(monkeypatch):
    """安全不能靠「关掉跟随」换：正常站内跳转必须跟得上。"""
    _install_dns(monkeypatch)
    fetched = []

    async def _fetch(url):
        fetched.append(url)
        return "/b" if url.endswith("/a") else None

    assert _run(follow_redirects("https://example.com/a", _fetch)) == "https://example.com/b"
    assert fetched == ["https://example.com/a", "https://example.com/b"]


def test_redirect_chain_beyond_limit_is_rejected(monkeypatch):
    """每一跳都合法（公网），但链子没完 —— 必须报跳数上限。"""
    _install_dns(monkeypatch)
    fetched = []

    async def _fetch(url):
        fetched.append(url)
        return f"https://www.example.com/hop-{len(fetched)}"

    with pytest.raises(UnsafeUrlError) as exc:
        _run(follow_redirects("https://example.com/start", _fetch))
    assert "上限" in str(exc.value)
    # 只有 MAX_REDIRECTS 跳被跟随，第 MAX_REDIRECTS+1 个目标从未被请求
    assert len(fetched) == MAX_REDIRECTS + 1
    assert all(u.startswith("https://") for u in fetched)


def test_every_hop_is_revalidated_even_when_host_looks_the_same(monkeypatch):
    """每跳都要重新解析：同一域名换一次 DNS 记录就能把链路指向内网。"""
    _install_dns(monkeypatch)
    calls = []
    original = url_guard.assert_safe_url

    async def _spy(url):
        calls.append(url)
        return await original(url)

    monkeypatch.setattr(url_guard, "assert_safe_url", _spy)

    async def _fetch(url):
        return "/next" if url.endswith("/a") else None

    _run(follow_redirects("https://example.com/a", _fetch))
    assert calls == ["https://example.com/a", "https://example.com/next"]
