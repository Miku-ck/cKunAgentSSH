"""文档交付意图识别 — 与 TaskType 正交的交付物判定与纪律文案。

从 intention.py 拆出（大文件纪律）：意图主模块只保留字段与调用点，文档判定
词典/排除规则/标题提取/纪律文案统一收在本模块，避免 intention.py 继续膨胀。
判定口径：必须同时命中文档动作与文档名词/格式；否定表达、能力/方式询问
（无具体交付请求）、对话导出、代码任务均不算。未指定格式时默认 md。
"""
from __future__ import annotations

from typing import Optional

from agent.intention_lexicon import (
    _COMPILED_DOC_ACTION,
    _COMPILED_DOC_FORMATS,
    _COMPILED_DOC_NEGATION,
    _COMPILED_DOC_NOUN,
    _COMPILED_DOC_OP_DEICTIC,
    _COMPILED_DOC_OP_READ_VERBS,
    _COMPILED_DOC_OP_VERBS,
    _DOC_FORMAT_MARKERS,
    _DOC_OP_ID_RE,
    _DOC_OP_READ_QUESTION_RE,
    _DOC_QUESTION_RE,
    _DOC_REQUEST_QUALIFIERS,
    _DOC_TITLE_RE,
    _any_match_wordbounded,
)

DOC_TYPE_LABELS = {
    "md": "Markdown",
    "txt": "纯文本",
    "docx": "Word",
    "pdf": "PDF",
    "xlsx": "Excel",
    "pptx": "PPT",
}


def detect_document_intent(task: str, text: str, text_zh: str) -> tuple[bool, Optional[str], str]:
    """识别文档交付意图，返回 (document_intent, document_type, title_hint)。"""
    if _any_match_wordbounded(_COMPILED_DOC_NEGATION, text, text_zh):
        return False, None, ""
    has_action = _any_match_wordbounded(_COMPILED_DOC_ACTION, text, text_zh)
    has_noun = _any_match_wordbounded(_COMPILED_DOC_NOUN, text, text_zh)
    if not (has_action and has_noun):
        return False, None, ""

    asks_question = (
        bool(_DOC_QUESTION_RE.search(task))
        or any(k in task for k in ("怎么", "如何", "怎样"))
        or "?" in task or "？" in task or "吗" in task
    )
    has_request = any(k in task for k in _DOC_REQUEST_QUALIFIERS)
    if asks_question and not has_request:
        return False, None, ""

    document_type = "md"
    for fmt, compiled in _COMPILED_DOC_FORMATS:
        if _any_match_wordbounded(compiled, text, text_zh):
            document_type = fmt
            break

    title_hint = ""
    m = _DOC_TITLE_RE.search(task)
    if m:
        title_hint = (m.group(1) or m.group(2) or "").strip()[:60]
    return True, document_type, title_hint


def _format_of(task: str, text: str, text_zh: str) -> Optional[str]:
    """命中的显式格式；未指定返回 None。

    同时出现多种格式（"把刚才的 Word 转成 PDF"）时取**最后一次出现**的格式，
    因为转换请求的目标格式通常在句尾，源格式只是被转换对象。
    """
    lowered = (task or "").lower()
    best: Optional[str] = None
    best_pos = -1
    for (fmt, compiled), (_, markers) in zip(_COMPILED_DOC_FORMATS, _DOC_FORMAT_MARKERS):
        if not _any_match_wordbounded(compiled, text, text_zh):
            continue
        pos = max((lowered.find(m.lower()) for m in markers), default=-1)
        if pos >= best_pos:
            best, best_pos = fmt, pos
    return best


def detect_document_operation(
    task: str, text: str, text_zh: str,
) -> tuple[str, Optional[str], str]:
    """识别文档操作，返回 (document_op, document_type, title_hint)。

    document_op 取值：``"generate"``（新建交付物，等价 document_intent=True）、
    ``"update"``（基于会话已有文档修改/转换，生成新版本）、``"read"``（读取已有
    文档内容）、``""``（非文档任务）。update/read 必须有明确指代（刚才/那份/文档
    id）并命中操作动词，避免把普通代码/日志任务误判成文档操作。
    """

    def _generate() -> tuple[str, Optional[str], str]:
        ok, dtype, title = detect_document_intent(task, text, text_zh)
        return ("generate", dtype, title) if ok else ("", None, "")

    if _any_match_wordbounded(_COMPILED_DOC_NEGATION, text, text_zh):
        return "", None, ""
    # 「把刚才的文档改成 Word」本身也命中生成动词（写/生成），必须先判 update/read；
    # 纯新建请求（"再帮我写一份"）不含 update/read 动词，会自然落回 _generate。
    deictic = _any_match_wordbounded(_COMPILED_DOC_OP_DEICTIC, text, text_zh)
    doc_id_hit = bool(_DOC_OP_ID_RE.search(task))
    if deictic or doc_id_hit:
        has_noun = _any_match_wordbounded(_COMPILED_DOC_NOUN, text, text_zh)
        fmt_marker = _format_of(task, text, text_zh)
        if has_noun or fmt_marker or doc_id_hit:
            if _any_match_wordbounded(_COMPILED_DOC_OP_VERBS, text, text_zh):
                return "update", fmt_marker, ""
            asks_content = bool(_DOC_OP_READ_QUESTION_RE.search(task))
            if asks_content or _any_match_wordbounded(
                _COMPILED_DOC_OP_READ_VERBS, text, text_zh,
            ):
                return "read", None, ""
    return _generate()


def document_discipline_guide(
    document_type: Optional[str], document_op: str = "generate",
) -> str:
    """文档交付/操作纪律（document_intent 或 document_op 命中时追加到引导语）。"""
    doc_type = document_type or "md"
    doc_label = DOC_TYPE_LABELS.get(doc_type, doc_type)
    if document_op == "update":
        keep_note = (
            f"目标格式：{doc_label}。" if document_type
            else "未指定目标格式，保持原文档格式。"
        )
        return (
            f"\n\n[文档更新纪律] 本任务是基于当前会话已有文档做修改/格式转换（{keep_note}）。"
            "先按需调用 document_read 核对原文，再调用 document_update 生成新版本"
            "（document_id 可省略，默认取当前会话最近一份文档；旧版本保留可访问）。"
            "content 传修改后的完整正文（仅改标题或格式时可省略 content 沿用原文）；"
            "不要把新内容只贴在回复里。成功后简要说明改动要点，并告知用户可点击下方卡片下载，"
            "不要输出内部 API 路径或下载链接。"
        )
    if document_op == "read":
        return (
            "\n\n[文档读取纪律] 本任务是读取当前会话已有文档的内容。"
            "直接调用 document_read（document_id 可省略，默认取当前会话最近一份文档；"
            "需读本地 Office 文件时传 path），据实际内容回答或总结，不要重新生成文档，"
            "也不要输出内部 API 路径或磁盘路径。"
        )
    return (
        f"\n\n[文档交付纪律] 本任务需要产出一份文档交付物（类型：{doc_label}）。"
        "先收集真实事实与上下文；内容较多（预计正文超过数千字或分多个大章节）时，"
        "先用 document_draft_create 保存提纲，再用 document_draft_section 逐节写入正文"
        "（可跨轮续跑，document_draft_status 查缺节），全部完成后调用 document_draft_finalize 合并落盘；"
        "短文档直接调用 document_generate。正文完整后必须把内容写入文档文件"
        "（不要只在回复里粘贴全文代替交付）；调用成功后在回复中给出文件名与"
        "简要要点，并告知用户可点击下方卡片下载（不要输出内部 API 路径或下载链接）。"
        "用户后续要求修改/转换这份文档时，用 document_update 基于它生成新版本。"
        "当前支持 Markdown（md）、纯文本（txt）、Word（docx）、PDF（pdf）、"
        "Excel（xlsx）、PPT（pptx）；若用户要求其他未支持格式，请说明限制并改用可用格式交付。"
        "PDF 由可选依赖 reportlab 渲染，若环境未安装依赖会明确提示，可改用 docx / md 交付。"
    )
