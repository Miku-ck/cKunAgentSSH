"""Office 文档（docx/xlsx/pptx）渲染生成与读取回归测试。"""
from __future__ import annotations

import asyncio
import io
import sys
import zipfile

import pytest

from agent.document_store import resolve_document, save_document
from agent.tools import ToolContext
from agent.tools.builtin.document_tools import DocumentGenerateTool, DocumentReadTool
from knowledge.parsers import ParseError, parse_document
from ooxml import extract_document_text
from routes.documents import download_document


def _generate(tmp_path, monkeypatch, fmt, title, content):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    tool = DocumentGenerateTool()
    result = asyncio.run(tool.execute(
        ToolContext(), title=title, content=content, format=fmt,
    ))
    assert result.success is True, result.error
    assert result.artifact is not None
    path = tmp_path / f"{result.artifact['id']}__{result.artifact['filename']}"
    assert path.is_file()
    assert path.read_bytes().startswith(b"PK")
    return result.artifact, path


def test_docx_render_and_extract_roundtrip(tmp_path, monkeypatch):
    content = "# 概述\n- 检查项 A\n\n| 主机 | 状态 |\n| --- | --- |\n| web-01 | 正常 |\n\n**重点** 文本"
    artifact, path = _generate(tmp_path, monkeypatch, "docx", "巡检报告", content)
    assert artifact["format"] == "docx"
    text = extract_document_text("docx", path.read_bytes())
    assert "巡检报告" in text
    assert "概述" in text and "检查项 A" in text
    assert "web-01 | 正常" in text
    assert "重点 文本" in text


def test_xlsx_render_and_extract_roundtrip(tmp_path, monkeypatch):
    artifact, path = _generate(
        tmp_path, monkeypatch, "xlsx", "主机清单", "主机,状态\nweb-01,正常\nweb-02,异常",
    )
    assert artifact["format"] == "xlsx"
    text = extract_document_text("xlsx", path.read_bytes())
    assert "主机清单" in text
    assert "主机 | 状态" in text
    assert "web-01 | 正常" in text and "web-02 | 异常" in text


def test_xlsx_supports_markdown_table_and_json(tmp_path, monkeypatch):
    md = "| 名称 | 数量 |\n| --- | --- |\n| CPU | 8 |"
    _, path = _generate(tmp_path, monkeypatch, "xlsx", "表一", md)
    assert "CPU | 8" in extract_document_text("xlsx", path.read_bytes())

    js = '[{"name": "内存", "size": "16G"}, {"name": "磁盘", "size": "500G"}]'
    _, path2 = _generate(tmp_path, monkeypatch, "xlsx", "表二", js)
    text = extract_document_text("xlsx", path2.read_bytes())
    assert "name | size" in text and "内存 | 16G" in text


def test_pptx_render_and_extract_roundtrip(tmp_path, monkeypatch):
    content = "# 第一页\n- 要点一\n- 要点二\n---\n# 第二页\n正文说明"
    artifact, path = _generate(tmp_path, monkeypatch, "pptx", "季度汇报", content)
    assert artifact["format"] == "pptx"
    text = extract_document_text("pptx", path.read_bytes())
    assert "第一页" in text and "要点一" in text and "要点二" in text
    assert "第二页" in text and "正文说明" in text


def test_document_read_tool_by_id_and_path(tmp_path, monkeypatch):
    artifact, path = _generate(tmp_path, monkeypatch, "docx", "报告", "# 标题\n内容正文")
    tool = DocumentReadTool()
    by_id = asyncio.run(tool.execute(ToolContext(), document_id=artifact["id"]))
    assert by_id.success is True and "内容正文" in by_id.output
    by_path = asyncio.run(tool.execute(ToolContext(), path=str(path)))
    assert by_path.success is True and "内容正文" in by_path.output


def test_document_read_tool_rejects_bad_inputs(tmp_path, monkeypatch):
    tool = DocumentReadTool()
    assert asyncio.run(tool.execute(ToolContext())).success is False
    assert asyncio.run(tool.execute(ToolContext(), document_id="0123456789ab")).success is False
    txt = tmp_path / "a.txt"
    txt.write_text("plain", encoding="utf-8")
    assert asyncio.run(tool.execute(ToolContext(), path=str(txt))).success is False
    broken = tmp_path / "broken.docx"
    broken.write_bytes(b"not a zip")
    res = asyncio.run(tool.execute(ToolContext(), path=str(broken)))
    assert res.success is False


def test_knowledge_parser_reads_generated_xlsx_and_pptx(tmp_path, monkeypatch):
    _, xlsx_path = _generate(tmp_path, monkeypatch, "xlsx", "资产表", "主机,状态\nweb-01,正常")
    assert "web-01 | 正常" in parse_document(xlsx_path.read_bytes(), "资产表.xlsx")
    _, pptx_path = _generate(tmp_path, monkeypatch, "pptx", "汇报", "# 封面\n- 结论")
    assert "封面" in parse_document(pptx_path.read_bytes(), "汇报.pptx")
    with pytest.raises(ParseError):
        parse_document(b"not a zip", "bad.xlsx")


def test_download_route_media_type_for_office(tmp_path, monkeypatch):
    artifact, _ = _generate(tmp_path, monkeypatch, "xlsx", "表", "a,b\n1,2")
    response = asyncio.run(download_document(artifact["id"]))
    assert response.media_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_document_pdf_without_reportlab_is_explicitly_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("CKUN_DOCUMENTS_DIR", str(tmp_path))
    for name in ("reportlab", "reportlab.lib", "reportlab.pdfbase", "reportlab.platypus"):
        monkeypatch.setitem(sys.modules, name, None)
    tool = DocumentGenerateTool()
    res = asyncio.run(tool.execute(ToolContext(), title="报告", content="正文", format="pdf"))
    assert res.success is False
    assert "reportlab" in res.error and "docx" in res.error
    meta = save_document(title="标题", content="内容", fmt="pptx")
    assert resolve_document(meta["id"]) is not None


def test_docx_ordered_list_inline_styles_and_horizontal_rule(tmp_path, monkeypatch):
    content = "# 清单\n1. 第一项\n2. 第二项\n\n*斜体* 与 `code` 和 **加粗**\n\n---"
    _, path = _generate(tmp_path, monkeypatch, "docx", "报告", content)
    raw = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert "word/numbering.xml" in zf.namelist()
        assert "numbering.xml" in zf.read("word/_rels/document.xml.rels").decode("utf-8")
        xml = zf.read("word/document.xml").decode("utf-8")
    assert "<w:numPr>" in xml and 'w:numId w:val="1"' in xml
    assert "<w:i/>" in xml and "<w:rFonts" in xml and "<w:pBdr>" in xml
    text = extract_document_text("docx", raw)
    assert "第一项" in text and "斜体" in text and "code" in text and "加粗" in text


def test_xlsx_multi_sheet_header_style_width_numeric(tmp_path, monkeypatch):
    content = "## 一月\n| 项目 | 数量 |\n| --- | --- |\n| A | 1 |\n\n## 二月\n| 项目 | 数量 |\n| --- | --- |\n| B | 2.5 |"
    _, path = _generate(tmp_path, monkeypatch, "xlsx", "统计", content)
    raw = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = zf.namelist()
        assert "xl/worksheets/sheet1.xml" in names and "xl/worksheets/sheet2.xml" in names
        sheet1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        workbook = zf.read("xl/workbook.xml").decode("utf-8")
        styles = zf.read("xl/styles.xml").decode("utf-8")
    assert "一月" in workbook and "二月" in workbook
    assert "<cols>" in sheet1 and '<c r="A1" t="inlineStr" s="1">' in sheet1
    assert '<c r="B2"><v>1</v></c>' in sheet1
    assert "<b/>" in styles and 'fillId="2"' in styles
    text = extract_document_text("xlsx", raw)
    assert "## 一月" in text and "## 二月" in text and "A | 1" in text and "B | 2.5" in text


def test_pptx_bullet_hierarchy_section_and_speaker_notes(tmp_path, monkeypatch):
    content = "# 封面\n> 演讲者备注内容\n\n---\n# 目录\n- 一级\n  - 二级\n\n---\n## 正文\n- 要点"
    _, path = _generate(tmp_path, monkeypatch, "pptx", "汇报", content)
    raw = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = zf.namelist()
        assert "ppt/notesSlides/notesSlide1.xml" in names
        assert "ppt/notesMasters/notesMaster1.xml" in names
        slide1 = zf.read("ppt/slides/slide1.xml").decode("utf-8")
        slide2 = zf.read("ppt/slides/slide2.xml").decode("utf-8")
        notes = zf.read("ppt/notesSlides/notesSlide1.xml").decode("utf-8")
        pres = zf.read("ppt/presentation.xml").decode("utf-8")
    assert 'algn="ctr"' in slide1
    assert 'marL="800100"' in slide2 or 'lvl="1"' in slide2
    assert "演讲者备注内容" in notes
    assert "notesMasterIdLst" in pres
    text = extract_document_text("pptx", raw)
    assert "封面" in text and "一级" in text and "二级" in text and "要点" in text
