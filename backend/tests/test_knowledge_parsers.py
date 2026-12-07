"""知识库解析器的分派与显式失败 —— 解析层绝不能静默产出空文档。

钉住三件事：
- 各类型分派正确（扩展名优先，mime 兜底）；
- 依赖缺失时抛 ParseError 且消息带安装提示 —— 用 monkeypatch 把模块打成「导入失败」
  （sys.modules 里塞 None），不依赖本机装没装 pypdf / python-docx；
- 不支持的扩展名 / 空文件 / 提取不到正文一律 ParseError。
"""
import sys
import types

import pytest

from knowledge.parsers import ParseError, parse_document


# ── 分派：文本类 ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "runbook.md", "notes.txt", "app.log", "conf.json", "conf.yaml", "conf.yml",
    "deploy.sh", "main.py", "svc.ts", "nginx.conf", "pom.xml", "hosts.ini",
])
def test_text_like_extensions_decode_as_utf8(name):
    assert parse_document("步骤一".encode("utf-8"), name) == "步骤一"


def test_text_like_uses_replace_on_invalid_bytes():
    """与 /chat/upload 同口径：半个 GBK 字节不该让整篇解析失败。"""
    text = parse_document(b"ok\xff\xfe end", "a.txt")
    assert "ok" in text and "end" in text
    assert "\ufffd" in text


def test_leading_bom_is_stripped():
    """留着 BOM 的话首片标题会变成 `<BOM># 标题`，标题路径直接失真。"""
    assert parse_document("\ufeff# 标题\n".encode("utf-8"), "a.md") == "# 标题\n"


def test_path_traversal_in_filename_is_ignored():
    assert parse_document(b"x", "../../etc/passwd.md") == "x"


def test_mime_is_used_only_when_extension_is_unknown():
    assert parse_document(b"hi", "README", "text/plain; charset=utf-8") == "hi"
    # 扩展名认识时扩展名赢：.md 即使被浏览器报成 text/html 也按文本解
    assert parse_document(b"# t", "a.md", "text/html") == "# t"


# ── 分派：不支持 / 空 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,mime", [
    ("a.exe", "application/octet-stream"),
    ("a.zip", ""),
    ("a.doc", "application/msword"),
    ("a.png", "image/png"),
    ("a.bin", ""),
])
def test_unsupported_type_raises_parse_error(name, mime):
    with pytest.raises(ParseError) as exc:
        parse_document(b"data", name, mime)
    assert "不支持的文件类型" in str(exc.value)


def test_empty_data_raises_parse_error():
    with pytest.raises(ParseError) as exc:
        parse_document(b"", "a.md")
    assert "为空" in str(exc.value)


# ── 依赖缺失：必须显式失败并给安装提示 ───────────────────────────────────────

def test_pdf_without_pypdf_raises_with_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)   # None ⇒ import 抛 ImportError
    with pytest.raises(ParseError) as exc:
        parse_document(b"%PDF-1.7", "manual.pdf")
    msg = str(exc.value)
    assert "pypdf" in msg and "pip install pypdf" in msg


def test_docx_without_python_docx_raises_with_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(ParseError) as exc:
        parse_document(b"PK\x03\x04", "manual.docx")
    msg = str(exc.value)
    assert "python-docx" in msg and "pip install python-docx" in msg


def test_pdf_and_docx_dispatch_by_mime_without_extension(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)
    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(ParseError) as pdf_exc:
        parse_document(b"%PDF-1.7", "noext", "application/pdf")
    assert "pypdf" in str(pdf_exc.value)
    with pytest.raises(ParseError) as docx_exc:
        parse_document(
            b"PK\x03\x04", "noext",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert "python-docx" in str(docx_exc.value)


# ── PDF：装了依赖时的行为（用假模块钉住，不要求本机装 pypdf）─────────────────

def _fake_pypdf(monkeypatch, *, encrypted=False, pages=("第一页", "第二页"),
                broken=False):
    mod = types.ModuleType("pypdf")

    class _Page:
        def __init__(self, text):
            self._text = text

        def extract_text(self):
            return self._text

    class _Reader:
        def __init__(self, _stream):
            if broken:
                raise ValueError("EOF marker not found")
            self.is_encrypted = encrypted
            self.pages = [_Page(t) for t in pages]

    mod.PdfReader = _Reader
    monkeypatch.setitem(sys.modules, "pypdf", mod)


def test_pdf_joins_pages(monkeypatch):
    _fake_pypdf(monkeypatch)
    assert parse_document(b"%PDF", "a.pdf") == "第一页\n\n第二页"


def test_encrypted_pdf_raises(monkeypatch):
    _fake_pypdf(monkeypatch, encrypted=True)
    with pytest.raises(ParseError) as exc:
        parse_document(b"%PDF", "a.pdf")
    assert "加密" in str(exc.value)


def test_zero_page_pdf_raises(monkeypatch):
    _fake_pypdf(monkeypatch, pages=())
    with pytest.raises(ParseError) as exc:
        parse_document(b"%PDF", "a.pdf")
    assert "没有任何页面" in str(exc.value)


def test_pdf_without_extractable_text_raises(monkeypatch):
    """扫描图片版 PDF：提取不到文本必须报错，而不是入库一篇空知识。"""
    _fake_pypdf(monkeypatch, pages=("   ", ""))
    with pytest.raises(ParseError) as exc:
        parse_document(b"%PDF", "a.pdf")
    assert "未提取到任何文本" in str(exc.value)


def test_corrupt_pdf_raises_with_reason(monkeypatch):
    _fake_pypdf(monkeypatch, broken=True)
    with pytest.raises(ParseError) as exc:
        parse_document(b"%PDF", "a.pdf")
    assert "PDF 解析失败" in str(exc.value)


# ── Word：装了依赖时的行为 ──────────────────────────────────────────────────

def _fake_docx(monkeypatch):
    mod = types.ModuleType("docx")

    class _Para:
        def __init__(self, text):
            self.text = text

    class _Cell:
        def __init__(self, text):
            self.text = text

    class _Row:
        def __init__(self, cells):
            self.cells = [_Cell(c) for c in cells]

    class _Table:
        def __init__(self, rows):
            self.rows = [_Row(r) for r in rows]

    class _Document:
        def __init__(self, _stream):
            self.paragraphs = [_Para("变更步骤"), _Para("   "), _Para("回滚方式")]
            self.tables = [_Table([["步骤", "命令"], ["停服务", "systemctl stop x"]])]

    mod.Document = _Document
    monkeypatch.setitem(sys.modules, "docx", mod)


def test_docx_keeps_paragraphs_and_tables(monkeypatch):
    _fake_docx(monkeypatch)
    text = parse_document(b"PK\x03\x04", "a.docx")
    assert "变更步骤" in text and "回滚方式" in text
    assert "步骤 | 命令" in text           # 表格行不能丢，变更步骤常写在表里
    assert "systemctl stop x" in text


def test_docx_without_text_raises(monkeypatch):
    mod = types.ModuleType("docx")

    class _Document:
        def __init__(self, _stream):
            self.paragraphs = []
            self.tables = []

    mod.Document = _Document
    monkeypatch.setitem(sys.modules, "docx", mod)
    with pytest.raises(ParseError) as exc:
        parse_document(b"PK\x03\x04", "a.docx")
    assert "未提取到任何文本" in str(exc.value)


# ── HTML：trafilatura 优先，缺失降级并留日志 ────────────────────────────────

_PAGE = (
    "<html><head><style>body{color:red}</style>"
    "<script>var secret = 'do-not-leak';</script></head>"
    "<body><h1>变更单</h1><p>先停服务&amp;再回滚</p></body></html>"
).encode("utf-8")


def test_html_falls_back_to_builtin_strip_when_trafilatura_missing(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "trafilatura", None)
    with caplog.at_level("DEBUG"):
        text = parse_document(_PAGE, "a.html")
    assert "变更单" in text
    assert "先停服务&再回滚" in text          # 实体要解
    assert "do-not-leak" not in text          # script/style 整段丢弃
    assert "<" not in text
    assert any("trafilatura" in r.message for r in caplog.records), "降级必须留日志"


def test_html_prefers_trafilatura_when_available(monkeypatch):
    mod = types.ModuleType("trafilatura")
    mod.extract = lambda _html: "抽取出的正文"
    monkeypatch.setitem(sys.modules, "trafilatura", mod)
    assert parse_document(_PAGE, "a.html") == "抽取出的正文"


def test_html_falls_back_when_trafilatura_returns_nothing(monkeypatch, caplog):
    mod = types.ModuleType("trafilatura")
    mod.extract = lambda _html: None
    monkeypatch.setitem(sys.modules, "trafilatura", mod)
    with caplog.at_level("DEBUG"):
        text = parse_document(_PAGE, "a.html")
    assert "变更单" in text
    assert any("降级" in r.message for r in caplog.records)


def test_html_without_any_body_raises(monkeypatch):
    monkeypatch.setitem(sys.modules, "trafilatura", None)
    with pytest.raises(ParseError) as exc:
        parse_document(b"<html><body></body></html>", "a.html")
    assert "未提取到任何正文" in str(exc.value)
