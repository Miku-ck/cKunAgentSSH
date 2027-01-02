"""Office 文档扩展渲染（xlsx 多表/样式/数字类型，pptx 备注页）— 从 ooxml.py 拆出。

ooxml.py 体积门禁（≤800 行）下的域拆分：本模块只承载较新的扩展渲染细节，
公共入口仍是 ooxml.render_document / extract_document_text；常量与解析复用 ooxml。
"""
from __future__ import annotations

import re

from ooxml import (
    A_NS,
    P_NS,
    R_NS,
    S_NS,
    _attr,
    _col_letter,
    _esc,
    _parse_rows,
    _pptx_grp,
    _sheet_name,
    _zip_bytes,
)

_XLSX_NUMERIC_RE = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$")


def _split_xlsx_sheets(title: str, content: str) -> list[tuple[str, str]]:
    """按 ##/### 或 Markdown H1/H2 标题切分工作表；无标题则单表（表名取文档标题）。"""
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    sections: list[tuple[str, list[str]]] = []
    name = ""
    buf: list[str] = []
    for line in text.split("\n"):
        m = re.match(r"^#{1,2}\s+(.*\S)\s*$", line.strip())
        if m:
            if any(ln.strip() for ln in buf):
                sections.append((name or title or "Sheet1", buf))
            name = m.group(1).strip()
            buf = []
        else:
            buf.append(line)
    if any(ln.strip() for ln in buf):
        sections.append((name or title or "Sheet1", buf))
    if not sections:
        return [(_sheet_name(title), content or "")]
    return [(raw_name, "\n".join(lines)) for raw_name, lines in sections]


def _display_width(value: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in str(value or ""))


def render_xlsx(title: str, content: str) -> bytes:
    """渲染 xlsx：多工作表、表头样式、列宽自适应、数值单元格类型。"""
    sheets_src = _split_xlsx_sheets(title, content)
    names: list[str] = []
    used: set[str] = set()
    for raw_name, _ in sheets_src:
        base = _sheet_name(raw_name)
        name = base
        tail = 2
        while name.lower() in used:
            suffix = f"_{tail}"
            name = base[:31 - len(suffix)] + suffix
            tail += 1
        used.add(name.lower())
        names.append(name)
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<styleSheet xmlns="{S_NS}">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE5E7EB"/>'
        '<bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
        "</cellXfs></styleSheet>"
    )
    parts: dict[str, str | bytes] = {}
    for idx, ((_, body), name) in enumerate(zip(sheets_src, names), start=1):
        rows = _parse_rows(body) or [[""]]
        rows = [["" if cell is None else str(cell) for cell in row] for row in rows]
        width = max((len(r) for r in rows), default=1)
        col_widths = [8] * width
        for row in rows:
            for c_idx, value in enumerate(row):
                col_widths[c_idx] = max(col_widths[c_idx], min(60, _display_width(value) + 2))
        cols = "".join(
            f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
            for i, w in enumerate(col_widths, start=1)
        )
        xml_rows: list[str] = []
        for r_idx, row in enumerate(rows, start=1):
            cells = []
            for c_idx in range(width):
                value = row[c_idx] if c_idx < len(row) else ""
                ref = f"{_col_letter(c_idx)}{r_idx}"
                if r_idx == 1:
                    cells.append(
                        f'<c r="{ref}" t="inlineStr" s="1"><is>'
                        f'<t xml:space="preserve">{_esc(value)}</t></is></c>'
                    )
                elif _XLSX_NUMERIC_RE.match(value.strip()):
                    cells.append(f'<c r="{ref}"><v>{value.strip()}</v></c>')
                else:
                    cells.append(
                        f'<c r="{ref}" t="inlineStr"><is>'
                        f'<t xml:space="preserve">{_esc(value)}</t></is></c>'
                    )
            xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
        parts[f"xl/worksheets/sheet{idx}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{S_NS}">'
            + (f"<cols>{cols}</cols>" if cols else "")
            + f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
        )
    sheet_entries = "".join(
        f'<sheet name="{_attr(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, name in enumerate(names, start=1)
    )
    style_rid = len(names) + 1
    parts["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{S_NS}" xmlns:r="{R_NS}"><sheets>{sheet_entries}</sheets></workbook>'
    )
    parts["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(names) + 1)
        )
        + f'<Relationship Id="rId{style_rid}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/></Relationships>'
    )
    ws_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(names) + 1)
    )
    parts["[Content_Types].xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + ws_overrides
        + '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    parts["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    parts["xl/styles.xml"] = styles
    return _zip_bytes(parts)


def notes_slide(notes: list[str]) -> str:
    """生成单页演讲者备注 XML。"""
    paras = "".join(
        f'<a:p><a:r><a:rPr lang="zh-CN" sz="1200"/><a:t>{_esc(n)}</a:t></a:r></a:p>'
        for n in notes
    ) or "<a:p/>"
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notes xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        f"<p:cSld><p:spTree>{_pptx_grp()}"
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Notes Placeholder"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="685800" y="4343400"/>'
        '<a:ext cx="5486400" cy="3200400"/></a:xfrm></p:spPr>'
        f"<p:txBody><a:bodyPr/><a:lstStyle/>{paras}</p:txBody></p:sp>"
        "</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>"
    )


def notes_master() -> str:
    """生成备注母版 XML（与 notesSlide 配套）。"""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notesMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        f"<p:cSld><p:spTree>{_pptx_grp()}</p:spTree></p:cSld>"
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" '
        'accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" '
        'accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:notesStyle><a:lvl1pPr><a:defRPr sz="1200"/></a:lvl1pPr></p:notesStyle>'
        "</p:notesMaster>"
    )
