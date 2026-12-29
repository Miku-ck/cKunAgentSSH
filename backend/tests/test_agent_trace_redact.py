"""轨迹脱敏与 secret_redact 共用同一份凭据模式的回归测试。"""
from __future__ import annotations

from agent_trace.redact import redact_text, redact_value


def test_credential_patterns_shared_with_secret_redact():
    """URL userinfo、mysql -p、Bearer、sk- 等形态在轨迹落盘前必须脱敏。"""
    text = (
        "mysql -uroot -pS3cretPass db "
        "https://admin:hunter2@example.com/v1 "
        "Authorization: Bearer abcdefghijklmnop "
        "sk-abcdefghijklmnopqrstuvwxyz"
    )
    masked = redact_text(text)
    for secret in ("S3cretPass", "hunter2", "abcdefghijklmnop", "sk-abcdefghijklmnopqrstuvwxyz"):
        assert secret not in masked
    assert masked.count("***") >= 4


def test_trace_specific_pii_still_masked():
    """轨迹视图特有的手机号/邮箱/私钥块仍保留脱敏。"""
    out = redact_text("联系 13800138000 或 admin@example.com")
    assert "13800138000" not in out
    assert "admin@example.com" not in out
    assert out.count("***") >= 2
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIB\n-----END RSA PRIVATE KEY-----"
    assert "[REDACTED_KEY]" in redact_text(key)


def test_redact_value_masks_sensitive_keys_and_keeps_primitives():
    out = redact_value({"api_key": "k", "nested": [{"password": "p"}], "count": 3})
    assert out == {"api_key": "***", "nested": [{"password": "***"}], "count": 3}
