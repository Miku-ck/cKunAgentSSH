"""文档结构校验 — 落盘前的确定性检查（结构化中文错误，不抛异常）。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from agent.document_store import MAX_CONTENT_CHARS, normalize_format

MAX_TITLE_CHARS = 200
_CODE_FENCE_RE = re.compile(r"^\s*(```|~~~)", re.MULTILINE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FORMAT_HINT = "Markdown（md）、纯文本（txt）、Word（docx）、PDF（pdf）、Excel（xlsx）、PPT（pptx）"


@dataclass(frozen=True)
class ValidationIssue:
    """单条校验问题（field + code + 中文字句，供工具失败回灌模型）。"""

    field: str
    code: str
    message: str
    severity: str = "error"

    def to_dict(self) -> dict[str, str]:
        return {
            "field": self.field,
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
        }


@dataclass
class ValidationResult:
    """校验结果：errors 阻止落盘，warnings 只提示不阻断。"""

    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(item.severity == "error" for item in self.issues)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [item for item in self.issues if item.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [item for item in self.issues if item.severity == "warning"]

    @property
    def error_message(self) -> str:
        return "；".join(item.message for item in self.errors)

    def to_dict(self) -> dict[str, object]:
        return {"ok": self.ok, "issues": [item.to_dict() for item in self.issues]}


def _fence_count(content: str) -> int:
    return len(_CODE_FENCE_RE.findall(content or ""))


def validate_document(
    *,
    title: object,
    content: object,
    fmt: str,
    filename: str = "",
    max_chars: int = MAX_CONTENT_CHARS,
) -> ValidationResult:
    """校验标题/正文/格式/文件名；返回结构化问题列表（确定性、无副作用）。"""
    issues: list[ValidationIssue] = []
    normalized = normalize_format(fmt or "md")
    if normalized is None:
        issues.append(ValidationIssue(
            "format", "invalid_format",
            f"不支持的文档格式「{fmt}」：当前支持 {_FORMAT_HINT}。请改用可用格式交付并说明限制。",
        ))
    clean_title = title.strip() if isinstance(title, str) else ""
    if not clean_title:
        issues.append(ValidationIssue("title", "empty_title", "文档标题不能为空。"))
    else:
        if len(clean_title) > MAX_TITLE_CHARS:
            issues.append(ValidationIssue(
                "title", "title_too_long", f"文档标题过长（上限 {MAX_TITLE_CHARS} 字符）。",
            ))
        if _CONTROL_RE.search(clean_title):
            issues.append(ValidationIssue("title", "title_invalid_chars", "文档标题包含非法控制字符。"))
    if not isinstance(content, str) or not content.strip():
        issues.append(ValidationIssue("content", "empty_content", "文档内容不能为空，请先撰写完整正文。"))
    else:
        if len(content) > max_chars:
            issues.append(ValidationIssue(
                "content", "content_too_long", f"文档内容过长（上限 {max_chars} 字符）。",
            ))
        fences = _fence_count(content)
        if fences % 2 == 1:
            if normalized == "md":
                issues.append(ValidationIssue(
                    "content", "unbalanced_code_fence",
                    "Markdown 代码块围栏（```）未闭合，请补齐后再试。",
                ))
            elif normalized in ("docx", "pdf", "pptx"):
                issues.append(ValidationIssue(
                    "content", "unbalanced_code_fence",
                    "Markdown 代码块围栏（```）未闭合，可能导致渲染异常。",
                    severity="warning",
                ))
    if filename and _CONTROL_RE.search(filename):
        issues.append(ValidationIssue("filename", "filename_invalid_chars", "文件名不能包含控制字符。"))
    return ValidationResult(issues)
