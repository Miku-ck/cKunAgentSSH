"""Office 文档（docx / xlsx / pptx）纯标准库生成与读取。

不依赖 python-docx / openpyxl / python-pptx：三种格式本质都是 OOXML（ZIP + XML），
用标准库 zipfile + xml.etree 即可生成可被 Office/WPS 打开的真实文件并提取文本。
- render_document(fmt, title, content) -> bytes：把 Markdown/纯文本/表格内容渲染为
  对应格式（docx 标题/列表/表格、xlsx 工作表、pptx 幻灯片）。
- extract_document_text(fmt, data) -> str：从字节流提取可读文本（供 document_read
  工具与知识库解析使用）。

渲染口径保持简单、可预期：Markdown 常见结构（标题/列表/表格/分隔线）被识别为
对应 Office 结构；其余行按普通段落/行/要点处理，不引入外部依赖与宏。
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

_OFFICE_FORMATS = ("docx", "xlsx", "pptx")


def _esc(text: str) -> str:
    return _xml_escape(str(text or ""))


def _attr(text: str) -> str:
    return _xml_escape(str(text or ""), {'"': "&quot;"})

def _zip_bytes(parts: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ──────────────────────────────────────────────────────────────────────────────
# DOCX
# ──────────────────────────────────────────────────────────────────────────────

_DOCX_INLINE_RE = re.compile(
    r"\*\*(.+?)\*\*|`([^`\n]+?)`|\*(?!\*)([^*\n]+?)\*(?!\*)|_(?!_)([^_\n]+?)_(?!_)"
)


def _docx_run(text: str, bold: bool = False, italic: bool = False, code: bool = False) -> str:
    bits = []
    if code:
        bits.append('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>')
    if bold:
        bits.append("<w:b/>")
    if italic:
        bits.append("<w:i/>")
    if code:
        bits.append('<w:shd w:val="clear" w:color="auto" w:fill="F3F4F6"/><w:sz w:val="18"/>')
    rpr = f"<w:rPr>{''.join(bits)}</w:rPr>" if bits else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{_esc(text)}</w:t></w:r>'


def _docx_inline(text: str) -> str:
    """把 **加粗** / *斜体* / `行内代码` 标记渲染为对应 run，其余按普通文本。"""
    parts: list[str] = []
    pos = 0
    for m in _DOCX_INLINE_RE.finditer(text):
        if m.start() > pos:
            parts.append(_docx_run(text[pos:m.start()]))
        if m.group(1) is not None:
            parts.append(_docx_run(m.group(1), bold=True))
        elif m.group(2) is not None:
            parts.append(_docx_run(m.group(2), code=True))
        elif m.group(3) is not None:
            parts.append(_docx_run(m.group(3), italic=True))
        else:
            parts.append(_docx_run(m.group(4), italic=True))
        pos = m.end()
    if pos < len(text):
        parts.append(_docx_run(text[pos:]))
    return "".join(parts) or _docx_run(text)


def _docx_paragraph(
    text: str, style: str = "", prefix: str = "", num_id: int | None = None,
) -> str:
    props = []
    if style:
        props.append(f'<w:pStyle w:val="{style}"/>')
    if num_id is not None:
        props.append(f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{num_id}"/></w:numPr>')
    ppr = f"<w:pPr>{''.join(props)}</w:pPr>" if props else ""
    body = _docx_inline(prefix + text)
    return f"<w:p>{ppr}{body}</w:p>"


def _docx_hr() -> str:
    border = '<w:bottom w:val="single" w:sz="6" w:space="1" w:color="auto"/>'
    return f"<w:p><w:pPr><w:pBdr>{border}</w:pBdr></w:pPr></w:p>"


def _split_md_table(lines: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in lines:
        stripped = line.strip().strip("|")
        cells = [c.strip() for c in stripped.split("|")]
        if cells and all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
            continue  # markdown 表头分隔行
        rows.append(cells)
    return rows


def _docx_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    borders = "".join(
        f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        for side in ("top", "left", "bottom", "right", "insideH", "insideV")
    )
    grid = "".join('<w:gridCol w:w="2000"/>' for _ in range(width))
    body: list[str] = []
    for r in rows:
        cells = []
        for i in range(width):
            value = r[i] if i < len(r) else ""
            cells.append(
                f'<w:tc><w:tcPr><w:tcW w:w="0" w:type="auto"/></w:tcPr>'
                f"<w:p>{_docx_inline(value)}</w:p></w:tc>"
            )
        body.append(f"<w:tr>{''.join(cells)}</w:tr>")
    return (
        '<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/>'
        f"<w:tblBorders>{borders}</w:tblBorders></w:tblPr>"
        f"<w:tblGrid>{grid}</w:tblGrid>{''.join(body)}</w:tbl>"
    )


def _docx_body(content: str) -> str:
    lines = (content or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        # Markdown 表格块（连续含 | 的行）
        if stripped.startswith("|") and stripped.count("|") >= 2:
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            out.append(_docx_table(_split_md_table(block)))
            continue
        if re.match(r"^(?:-\s*){3,}$|^(?:\*\s*){3,}$|^(?:_\s*){3,}$", stripped):
            out.append(_docx_hr())
            i += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            level = min(6, len(heading.group(1)))
            out.append(_docx_paragraph(heading.group(2), style=f"Heading{level}"))
        elif re.match(r"^[-*+]\s+", stripped):
            out.append(_docx_paragraph(re.sub(r"^[-*+]\s+", "", stripped), prefix="• "))
        elif re.match(r"^\d+[.)]\s+", stripped):
            out.append(_docx_paragraph(re.sub(r"^\d+[.)]\s+", "", stripped), num_id=1))
        else:
            out.append(_docx_paragraph(stripped))
        i += 1
    return "".join(out) or _docx_paragraph("")


_DOCX_NUMBERING = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w:numbering xmlns:w="{W_NS}">'
    '<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>'
    '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
    '<w:lvlText w:val="%1."/><w:lvlJc w:val="left"/>'
    '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl></w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'
)

_DOCX_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w:styles xmlns:w="{W_NS}">'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
    '<w:name w:val="Normal"/></w:style>'
    + "".join(
        f'<w:style w:type="paragraph" w:styleId="Heading{i}">'
        f'<w:name w:val="heading {i}"/><w:basedOn w:val="Normal"/>'
        f'<w:pPr><w:outlineLvl w:val="{i - 1}"/></w:pPr>'
        f'<w:rPr><w:b/><w:sz w:val="{max(20, 36 - i * 2)}"/></w:rPr></w:style>'
        for i in range(1, 7)
    )
    + "</w:styles>"
)


def _render_docx(title: str, content: str) -> bytes:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body>'
        + _docx_paragraph(title, style="Heading1")
        + _docx_body(content)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/>'
        "</w:sectPr></w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/numbering.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" '
        'Target="numbering.xml"/></Relationships>'
    )
    return _zip_bytes({
        "[Content_Types].xml": content_types,
        "_rels/.rels": root_rels,
        "word/document.xml": document,
        "word/_rels/document.xml.rels": doc_rels,
        "word/styles.xml": _DOCX_STYLES,
        "word/numbering.xml": _DOCX_NUMBERING,
    })


def _extract_docx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    lines: list[str] = []
    body = root.find(f"{{{W_NS}}}body")
    if body is None:
        body = root

    def para_text(node) -> str:
        return "".join(t.text or "" for t in node.iter(f"{{{W_NS}}}t")).strip()

    for child in list(body):
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = para_text(child)
            if text:
                lines.append(text)
        elif tag == "tbl":
            for tr in child.findall(f"{{{W_NS}}}tr"):
                cells = [para_text(tc) for tc in tr.findall(f"{{{W_NS}}}tc")]
                row = " | ".join(c for c in cells if c)
                if row:
                    lines.append(row)
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────────────
# XLSX
# ──────────────────────────────────────────────────────────────────────────────

def _col_letter(idx: int) -> str:
    letters = ""
    idx += 1
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _parse_rows(content: str) -> list[list[str]]:
    """把内容解析为二维行：优先 JSON 数组，其次 Markdown 表格，再次 CSV/TSV，否则逐行。"""
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not text.strip():
        return []
    stripped = text.strip()
    if stripped[:1] in "[{":
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, list) and data and all(isinstance(r, (list, dict)) for r in data):
            rows: list[list[str]] = []
            if isinstance(data[0], dict):
                headers = list(data[0].keys())
                rows.append([str(h) for h in headers])
                rows.extend([[str(r.get(h, "")) for h in headers] for r in data])
            else:
                rows.extend([[str(c) for c in r] for r in data])
            return rows
    lines = [ln for ln in text.split("\n")]
    table_lines = [ln for ln in lines if ln.strip().startswith("|") and ln.strip().count("|") >= 2]
    if table_lines and len(table_lines) == len([ln for ln in lines if ln.strip()]):
        return _split_md_table(table_lines)
    delimiter = "\t" if "\t" in text else ("," if "," in text else "")
    if delimiter:
        import csv
        return [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    return [[ln.strip()] for ln in lines if ln.strip()]


def _sheet_name(title: str) -> str:
    cleaned = re.sub(r"[\\/?*\[\]:]", "", (title or "").strip())[:31]
    return cleaned or "Sheet1"


def _render_xlsx(title: str, content: str) -> bytes:
    from ooxml_ext import render_xlsx
    return render_xlsx(title, content)


def _xlsx_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    try:
        xml = zf.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(xml)
    values: list[str] = []
    for si in root.findall(f"{{{S_NS}}}si"):
        values.append("".join(t.text or "" for t in si.iter(f"{{{S_NS}}}t")))
    return values


def _col_index(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - 64)
    return max(0, idx - 1)


def _extract_xlsx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        workbook = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_map = {r.attrib.get("Id", ""): r.attrib.get("Target", "") for r in rels_xml}
        shared = _xlsx_shared_strings(zf)
        sheets = workbook.find(f"{{{S_NS}}}sheets")
        out: list[str] = []
        for sheet in list(sheets) if sheets is not None else []:
            name = sheet.attrib.get("name", "Sheet")
            rid = sheet.attrib.get(f"{{{R_NS}}}id", "")
            target = rel_map.get(rid, "")
            if not target:
                continue
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            try:
                sheet_root = ET.fromstring(zf.read(target))
            except (KeyError, ET.ParseError):
                continue
            rows_out: list[str] = []
            sheet_data = sheet_root.find(f"{{{S_NS}}}sheetData")
            for row in list(sheet_data) if sheet_data is not None else []:
                cells: dict[int, str] = {}
                for c in row.findall(f"{{{S_NS}}}c"):
                    idx = _col_index(c.attrib.get("r", "")) if c.attrib.get("r") else len(cells)
                    ctype = c.attrib.get("t", "")
                    if ctype == "inlineStr":
                        value = "".join(t.text or "" for t in c.iter(f"{{{S_NS}}}t"))
                    elif ctype == "s":
                        v = c.find(f"{{{S_NS}}}v")
                        pos = int(v.text) if v is not None and (v.text or "").isdigit() else -1
                        value = shared[pos] if 0 <= pos < len(shared) else ""
                    else:
                        v = c.find(f"{{{S_NS}}}v")
                        value = v.text if v is not None and v.text is not None else ""
                    cells[idx] = value
                if cells:
                    row_line = " | ".join(cells.get(i, "") for i in range(max(cells) + 1))
                    if row_line.strip(" |"):
                        rows_out.append(row_line)
            if rows_out:
                out.append(f"## {name}\n" + "\n".join(rows_out))
        return "\n\n".join(out)


# ──────────────────────────────────────────────────────────────────────────────
# PPTX
# ──────────────────────────────────────────────────────────────────────────────

_PPTX_THEME = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<a:theme xmlns:a="{A_NS}" name="Office Theme"><a:themeElements>'
    '<a:clrScheme name="Office">'
    '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
    '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
    '<a:dk2><a:srgbClr val="1F497D"/></a:dk2><a:lt2><a:srgbClr val="EEECE1"/></a:lt2>'
    '<a:accent1><a:srgbClr val="4F81BD"/></a:accent1>'
    '<a:accent2><a:srgbClr val="C0504D"/></a:accent2>'
    '<a:accent3><a:srgbClr val="9BBB59"/></a:accent3>'
    '<a:accent4><a:srgbClr val="8064A2"/></a:accent4>'
    '<a:accent5><a:srgbClr val="4BACC6"/></a:accent5>'
    '<a:accent6><a:srgbClr val="F79646"/></a:accent6>'
    '<a:hlink><a:srgbClr val="0000FF"/></a:hlink>'
    '<a:folHlink><a:srgbClr val="800080"/></a:folHlink></a:clrScheme>'
    '<a:fontScheme name="Office">'
    '<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
    '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
    "</a:fontScheme>"
    '<a:fmtScheme name="Office">'
    '<a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
    '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
    '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle>'
    '<a:effectStyle><a:effectLst/></a:effectStyle>'
    '<a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
    '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
    "</a:fmtScheme></a:themeElements></a:theme>"
)


def _pptx_grp() -> str:
    return (
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
    )


def _pptx_title_shape(text: str, centered: bool = False) -> str:
    ppr = '<a:pPr algn="ctr"/>' if centered else ""
    size = "4000" if centered else "3200"
    return (
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title 1"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="274638"/>'
        '<a:ext cx="8229600" cy="1143000"/></a:xfrm></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/>'
        f'<a:p>{ppr}<a:r><a:rPr lang="zh-CN" sz="{size}"/><a:t>{_esc(text)}</a:t></a:r></a:p>'
        "</p:txBody></p:sp>"
    )


def _pptx_body_shape(lines: list[tuple]) -> str:
    if not lines:
        paragraphs = "<a:p/>"
    else:
        chunks = []
        for item in lines:
            if len(item) == 2:
                line, bullet = item
                level = 0
            else:
                line, bullet, level = item
            lvl = max(0, min(4, int(level)))
            sz = max(1200, 1800 - lvl * 200)
            if bullet:
                char = "•" if lvl == 0 else "–"
                ppr = (
                    f'<a:pPr marL="{342900 + lvl * 457200}" indent="-285750" lvl="{lvl}">'
                    f'<a:buChar char="{char}"/></a:pPr>'
                )
            else:
                ppr = f'<a:pPr lvl="{lvl}"/>'
            chunks.append(
                f'<a:p>{ppr}<a:r><a:rPr lang="zh-CN" sz="{sz}"/>'
                f"<a:t>{_esc(line)}</a:t></a:r></a:p>"
            )
        paragraphs = "".join(chunks)
    return (
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Content Placeholder 2"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="1600200"/>'
        '<a:ext cx="8229600" cy="4525963"/></a:xfrm></p:spPr>'
        f"<p:txBody><a:bodyPr/><a:lstStyle/>{paragraphs}</p:txBody></p:sp>"
    )


def _parse_slides(title: str, content: str) -> list[dict[str, object]]:
    """把内容解析为幻灯片列表 [{'title','body','notes','kind'}]（body 含层级）。"""
    raw = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[list[str]] = []
    if re.search(r"^\s*---\s*$", raw, re.MULTILINE):
        blocks = [b.split("\n") for b in re.split(r"^\s*---\s*$", raw, flags=re.MULTILINE)]
    else:
        current: list[str] = []
        for line in raw.split("\n"):
            if re.match(r"^#{1,2}\s+", line.strip()):
                if any(x.strip() for x in current):
                    blocks.append(current)
                current = [line]
            else:
                current.append(line)
        if any(x.strip() for x in current):
            blocks.append(current)
    slides: list[dict[str, object]] = []
    for idx, block in enumerate(blocks):
        lines = [ln for ln in block if ln.strip()]
        if not lines:
            continue
        slide_title = title if idx == 0 and not re.match(r"^#{1,2}\s+", lines[0].strip()) else ""
        body: list[tuple[str, bool, int]] = []
        notes: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith(">"):
                if stripped.lstrip(">").strip():
                    notes.append(stripped.lstrip(">").strip())
                continue
            note_match = re.match(r"^(?:备注|演讲者备注|notes?)\s*[:：]\s*(.*)$", stripped, re.IGNORECASE)
            if note_match and note_match.group(1).strip():
                notes.append(note_match.group(1).strip())
            if note_match:
                continue
            heading = re.match(r"^#{1,2}\s+(.*)$", stripped)
            if heading:
                if not slide_title:
                    slide_title = heading.group(1).strip()
                else:
                    body.append((heading.group(1).strip(), False, 0))
                continue
            indent = len(line) - len(line.lstrip(" \t"))
            if re.match(r"^[-*+]\s+", stripped):
                body.append((re.sub(r"^[-*+]\s+", "", stripped), True, min(4, indent // 2)))
            else:
                body.append((stripped, False, 0))
        final_title = slide_title or (title if idx == 0 else f"幻灯片 {idx + 1}")
        kind = ("title" if idx == 0 else "section") if (slide_title and not body) else "content"
        slides.append({"title": final_title, "body": body, "notes": notes, "kind": kind})
    return slides or [{"title": title or "幻灯片 1", "body": [], "notes": [], "kind": "title"}]


def _render_pptx(title: str, content: str) -> bytes:
    from ooxml_ext import notes_master, notes_slide
    slides = _parse_slides(title, content)
    parts: dict[str, str | bytes] = {}
    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>',
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>',
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>',
        '<Override PartName="/ppt/theme/theme1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>',
    ]
    pres_rels = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" '
        'Target="slideMasters/slideMaster1.xml"/>',
    ]
    sld_ids: list[str] = []
    for i, slide in enumerate(slides, start=1):
        s_title = str(slide["title"])
        body = slide["body"]
        notes = slide["notes"]
        kind = str(slide["kind"])
        rid = f"rId{i + 1}"
        sld_ids.append(f'<p:sldId id="{255 + i}" r:id="{rid}"/>')
        pres_rels.append(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            f'Target="slides/slide{i}.xml"/>'
        )
        content_types.append(
            f'<Override PartName="/ppt/slides/slide{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        )
        slide_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:sld xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
            f"<p:cSld><p:spTree>{_pptx_grp()}"
            + _pptx_title_shape(s_title, centered=kind in ("title", "section"))
            + (_pptx_body_shape(body) if body else "")
            + "</p:spTree></p:cSld>"
            "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"
        )
        rel_entries = (
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" '
            'Target="../slideLayouts/slideLayout1.xml"/>'
        )
        if notes:
            rel_entries += (
                '<Relationship Id="rId2" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" '
                f'Target="../notesSlides/notesSlide{i}.xml"/>'
            )
            parts[f"ppt/notesSlides/notesSlide{i}.xml"] = notes_slide(notes)
            parts[f"ppt/notesSlides/_rels/notesSlide{i}.xml.rels"] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" '
                'Target="../notesMasters/notesMaster1.xml"/>'
                '<Relationship Id="rId2" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
                f'Target="../slides/slide{i}.xml"/></Relationships>'
            )
            content_types.append(
                f'<Override PartName="/ppt/notesSlides/notesSlide{i}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
            )
        slide_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{rel_entries}</Relationships>"
        )
        parts[f"ppt/slides/slide{i}.xml"] = slide_xml
        parts[f"ppt/slides/_rels/slide{i}.xml.rels"] = slide_rels
    notes_master_rid = f"rId{len(slides) + 2}"
    pres_rels.append(
        f'<Relationship Id="{notes_master_rid}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" '
        'Target="notesMasters/notesMaster1.xml"/>'
    )
    content_types.append(
        '<Override PartName="/ppt/notesMasters/notesMaster1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"/>'
    )
    content_types.append("</Types>")
    pres_rels.append("</Relationships>")

    sld_id_xml = "".join(sld_ids)
    presentation = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentation xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        f'<p:notesMasterIdLst><p:notesMasterId r:id="{notes_master_rid}"/></p:notesMasterIdLst>'
        f'<p:sldIdLst>{sld_id_xml}</p:sldIdLst>'
        '<p:sldSz cx="9144000" cy="6858000" type="screen4x3"/>'
        '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
    )
    master = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        f"<p:cSld><p:spTree>{_pptx_grp()}</p:spTree></p:cSld>"
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" '
        'accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" '
        'accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        '<p:txStyles><p:titleStyle><a:lvl1pPr algn="l"><a:defRPr sz="4400"/></a:lvl1pPr>'
        '</p:titleStyle><p:bodyStyle><a:lvl1pPr><a:defRPr sz="2000"/></a:lvl1pPr>'
        "</p:bodyStyle><p:otherStyle><a:defRPr/></p:otherStyle></p:txStyles></p:sldMaster>"
    )
    master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" '
        'Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" '
        'Target="../theme/theme1.xml"/></Relationships>'
    )
    layout = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldLayout xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" type="obj" preserve="1">'
        '<p:cSld name="Title and Content">'
        f"<p:spTree>{_pptx_grp()}{_pptx_title_shape('')}{_pptx_body_shape([])}</p:spTree>"
        "</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>"
    )
    layout_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" '
        'Target="../slideMasters/slideMaster1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="ppt/presentation.xml"/></Relationships>'
    )
    parts.update({
        "[Content_Types].xml": "".join(content_types),
        "_rels/.rels": root_rels,
        "ppt/presentation.xml": presentation,
        "ppt/_rels/presentation.xml.rels": "".join(pres_rels),
        "ppt/slideMasters/slideMaster1.xml": master,
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": master_rels,
        "ppt/slideLayouts/slideLayout1.xml": layout,
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": layout_rels,
        "ppt/notesMasters/notesMaster1.xml": notes_master(),
        "ppt/notesMasters/_rels/notesMaster1.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" '
            'Target="../theme/theme1.xml"/></Relationships>'
        ),
        "ppt/theme/theme1.xml": _PPTX_THEME,
    })
    return _zip_bytes(parts)


def _extract_pptx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        pres = ET.fromstring(zf.read("ppt/presentation.xml"))
        rels = ET.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
        rel_map = {r.attrib.get("Id", ""): r.attrib.get("Target", "") for r in rels}
        id_list = pres.find(f"{{{P_NS}}}sldIdLst")
        targets: list[str] = []
        for sld in list(id_list) if id_list is not None else []:
            rid = sld.attrib.get(f"{{{R_NS}}}id", "")
            target = rel_map.get(rid, "")
            if target:
                target = target.lstrip("/")
                if not target.startswith("ppt/"):
                    target = "ppt/" + target
                targets.append(target)
        if not targets:
            targets = sorted(
                n for n in zf.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
            )
        slides: list[str] = []
        for target in targets:
            try:
                root = ET.fromstring(zf.read(target))
            except (KeyError, ET.ParseError):
                continue
            lines: list[str] = []
            for para in root.iter(f"{{{A_NS}}}p"):
                text = "".join(t.text or "" for t in para.iter(f"{{{A_NS}}}t")).strip()
                if text:
                    lines.append(text)
            if lines:
                slides.append("\n".join(lines))
        return "\n\n".join(slides)


# ──────────────────────────────────────────────────────────────────────────────
# 统一入口
# ──────────────────────────────────────────────────────────────────────────────

def render_document(fmt: str, title: str, content: str) -> bytes:
    """渲染 Office 文档为字节流；仅支持 docx / xlsx / pptx。"""
    key = (fmt or "").strip().lower()
    if key == "docx":
        return _render_docx(title, content)
    if key == "xlsx":
        return _render_xlsx(title, content)
    if key == "pptx":
        return _render_pptx(title, content)
    raise ValueError(f"不支持的 Office 文档格式: {fmt}")


def extract_document_text(fmt: str, data: bytes) -> str:
    """从 Office 文档字节流提取文本；损坏/空内容抛 ValueError。"""
    key = (fmt or "").strip().lower().lstrip(".")
    if key not in _OFFICE_FORMATS:
        raise ValueError(f"不支持的 Office 文档格式: {fmt}")
    if not data:
        raise ValueError("文件内容为空")
    try:
        if key == "docx":
            text = _extract_docx(data)
        elif key == "xlsx":
            text = _extract_xlsx(data)
        else:
            text = _extract_pptx(data)
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as e:
        raise ValueError(f"{key} 文档解析失败（文件损坏或不是有效的 {key}）: {e}") from e
    if not text.strip():
        raise ValueError(f"{key} 文档未提取到任何文本")
    return text
