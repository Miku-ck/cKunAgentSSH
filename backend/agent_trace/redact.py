"""脱敏与大对象外置准备 — 脱敏必须发生在入队与落盘之前，明文绝不进 WAL。

凭据模式复用 ``secret_redact.redact_secrets`` 单一实现（URL userinfo、Bearer、
sk-、mysql -p / redis-cli -a / curl -u / --password 等），这里只补轨迹视图
特有的私钥块与手机号/邮箱 PII，避免两套脱敏规则漂移导致凭据漏进 trace 库。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from secret_redact import redact_secrets

INLINE_MAX_BYTES = 32 * 1024
SENSITIVE_KEYS = frozenset({
    "password", "passwd", "passphrase", "secret", "token", "access_token",
    "refresh_token", "api_key", "apikey", "authorization", "auth_token",
    "private_key", "credential", "credentials", "cookie", "set-cookie",
})

_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED_KEY]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "***"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+\b"), "***@***"),
]


def redact_text(text: str) -> str:
    out = redact_secrets(text)
    for pat, repl in _PII_PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_value(value: Any, _depth: int = 0, max_items: int = 400) -> Any:
    """递归脱敏并生成全新深拷贝：敏感 key 打码、字符串走正则；限制深度与列表宽度防巨型结构卡死。"""
    if _depth > 14:
        return "[TRUNCATED_DEPTH]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if ks.lower() in SENSITIVE_KEYS or any(t in ks.lower() for t in ("api_key", "password", "secret")):
                out[ks] = "***"
            else:
                out[ks] = redact_value(v, _depth + 1, max_items)
        return out
    if isinstance(value, (list, tuple)):
        items = list(value[:max_items])
        res = [redact_value(v, _depth + 1, max_items) for v in items]
        if len(value) > max_items:
            res.append(f"…(共 {len(value)} 项，其余省略)")
        return res
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return redact_text(str(value))


def prepare_payload(value: Any) -> dict[str, Any]:
    """生成 span 行存储载荷：小对象内联 JSON，超 32KB 转 blob（sha256 去重引用）。"""
    from .model import preview_of

    clean = redact_value(value)
    try:
        raw = json.dumps(clean, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        clean = str(clean)
        raw = json.dumps(clean, ensure_ascii=False)
    encoded = raw.encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    preview = preview_of(clean, 140)
    if len(encoded) <= INLINE_MAX_BYTES:
        return {
            "inline": raw, "blob": "", "preview": preview, "size": len(encoded),
        }
    return {
        "inline": "", "blob": digest, "preview": preview, "size": len(encoded),
        "blob_content": raw, "blob_bytes": len(encoded),
    }
