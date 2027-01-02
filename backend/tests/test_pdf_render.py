"""PDF 渲染与读取（可选依赖 reportlab / pypdf）回归测试。

本机未安装 reportlab/pypdf 时：显式拒绝路径与纯函数必跑；真实渲染用 importorskip 跳过。
"""
from __future__ import annotations

import asyncio
import sys

import pytest

from agent.document_store import read_document_text, save_document
from agent.pdf_render import (
    MAX_PDF_CONTENT_CHARS,
    PdfUnavailableError,
    bound_content,
    escape_pdf_text,
    inline_markup,
    render_pdf,
)
from agent.tools import ToolContext
from agent.tools.builtin.document_tools import DocumentGenerateTool, DocumentReadTool
from routes.documents import download_document, preview_document


def _block_reportlab(monkeypatch):
    for name in (
        "reportlab", "reportlab.lib", "reportlab.lib.colors", "reportlab.lib.pagesizes",
        "reportlab.lib.styles", "reportlab.pdfbase", "reportlab.pdfbase.cidfonts",
        "reportlab.pdfbase.ttfonts", "reportlab.platypus",
    ):
        monkeypatch.setitem(sys.modules, name, None)


def test_escape_and_inline_markup_are_pure_and_escaped():
    assert escape_pdf_text("a < b & c > d") == "a &lt; b &amp; c &gt; d"
    assert escape_pdf_text("中文正文") == "中文正文"
    markup = inline_markup("**重点** 与 *斜体* 和 `code <x>`")
    assert "<b>重点</b>" in markup
    assert "<i>斜体</i>" in markup
    assert "&lt;x&gt;" in markup


def test_bound_content_truncates_with_notice():
    long_text = "a" * 50
    bounded = bound_content(long_text, limit=10)
    assert bounded.startswith("aaaaaaaaaa")
    assert "已截断" in bounded
    assert len(bounded) < MAX_PDF_CONTENT_CHARS
    assert bound_content("short", limit=10) == "short"


def test_missing_reportlab_raises_explicit_chinese_error(monkeypatch):
    _block_reportlab(monkeypatch)
    with pytest.raises(PdfUnavailableError) as exc:
        render_pdf("标题", "正文")
    msg = str(exc.value)
    assert "PDF" in msg and "reportlab" in msg
    assert "docx" in msg and "Markdown" in msg


def test_pdf_generate_tool_rejects_explicitly_when_reportlab_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    _block_reportlab(monkeypatch)
    res = asyncio.run(DocumentGenerateTool().execute(
        ToolContext(), title="部署方案", content="# 方案\n正文", format="pdf",
    ))
    assert res.success is False
    assert "reportlab" in res.error
    assert "docx" in res.error and "Markdown" in res.error


def test_save_document_pdf_propagates_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    _block_reportlab(monkeypatch)
    with pytest.raises(PdfUnavailableError):
        save_document(title="报告", content="正文", fmt="pdf")


def test_read_document_text_pdf_without_pypdf_raises_value_error(tmp_path, monkeypatch):
    path = tmp_path / "sample.pdf"
    path.write_bytes(b"%PDF-1.4\n%%EOF")
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(ValueError) as exc:
        read_document_text(path, "pdf")
    assert "pypdf" in str(exc.value)


def test_document_read_pdf_path_reports_missing_pypdf(tmp_path, monkeypatch):
    path = tmp_path / "manual.pdf"
    path.write_bytes(b"%PDF-1.4\n%%EOF")
    monkeypatch.setitem(sys.modules, "pypdf", None)
    res = asyncio.run(DocumentReadTool().execute(ToolContext(), path=str(path)))
    assert res.success is False
    assert "pypdf" in res.error


def test_pdf_preview_degrades_without_pypdf_and_media_type(tmp_path, monkeypatch, db_file):
    from db import document_index

    document_index._reset_memo_for_tests()
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    doc_id = "abcdef123456"
    path = tmp_path / f"{doc_id}__测试报告.pdf"
    path.write_bytes(b"%PDF-1.4\n%%EOF")
    document_index.record_document({
        "id": doc_id, "title": "测试报告", "format": "pdf",
        "filename": "测试报告.pdf", "size_bytes": path.stat().st_size, "version": 1,
    })
    monkeypatch.setitem(sys.modules, "pypdf", None)
    prev = asyncio.run(preview_document(doc_id))
    assert prev["id"] == doc_id and prev["format"] == "pdf"
    assert prev["content"] == "" and "pypdf" in prev["content_error"]
    assert prev["structured"]["blocks"] == []
    assert len(prev["versions"]) == 1 and prev["versions"][0]["id"] == doc_id
    resp = asyncio.run(download_document(doc_id))
    assert resp.media_type == "application/pdf"


def test_render_pdf_real_bytes_when_reportlab_available():
    pytest.importorskip("reportlab")
    data = render_pdf("测试标题", "# 一级标题\n- 列表 **重点**\n\n段落 & <特殊>")
    assert data.startswith(b"%PDF")
    assert len(data) > 100
