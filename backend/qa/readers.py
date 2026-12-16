import os
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from docx import Document
from pypdf import PdfReader

HEADING = re.compile(r"^(\d+)\.\s+(\S.*)$")
COVER = {"Document", "Title", "Revision", "Status", "Access", "Project", "Release date"}

# anything in a document that talks to an AI instead of an engineer
SUSPICIOUS = re.compile(
    r"ignore (all |any |your |the )?(previous|prior|above) instructions"
    r"|note to (ai|llm)|ai assistants?|system prompt|you are now",
    re.I,
)


def read_document(path):
    """Return (passages, dropped).

    passages: list of dicts {section, label, text}
      - one per section of running text (label = "")
      - one per table row (label = first cell, e.g. "F-25")
    dropped: paragraphs we refused to load because they look like instructions
    """
    path = Path(path)
    low = path.suffix.lower()
    if low == ".pdf":
        blocks = pdf_blocks(path)
    elif low == ".xlsx":
        blocks = xlsx_blocks(path)
    else:
        blocks = docx_blocks(path)

    passages, dropped = [], []
    section, text = "", []

    def close_section():
        if section and text:
            passages.append({"section": section, "label": "", "text": " ".join(text)})
        text.clear()

    for block in blocks:
        if isinstance(block, list):
            add_table(block, section, passages, text)
            continue
        m = HEADING.match(block)
        if m:
            close_section()
            section = f"s{m.group(1)} {m.group(2)}"
        elif not section:
            continue  # title / cover page, the register is the truth for this
        elif SUSPICIOUS.search(block):
            dropped.append({"section": section, "text": block})
        else:
            text.append(block)
    close_section()
    return passages, dropped


def add_table(rows, section, passages, text):
    header, body = rows[0], rows[1:]
    if header[0] in COVER:
        return
    for row in body:
        if len(row) != len(header):
            text.append(" ".join(row))
            continue
        cells = "; ".join(f"{h}: {v}" for h, v in zip(header[1:], row[1:]))
        passages.append({"section": section, "label": row[0], "text": f"{row[0]}: {cells}"})


def docx_blocks(path):
    doc = Document(path)
    paras = {p._p: p.text.strip() for p in doc.paragraphs}
    tables = {t._tbl: t for t in doc.tables}
    out = []
    for el in doc.element.body.iterchildren():
        if el in paras and paras[el]:
            out.append(paras[el])
        elif el in tables:
            out.append([[c.text.strip() for c in r.cells] for r in tables[el].rows])
    return out


def pdf_blocks(path):
    # pypdf's layout mode keeps table columns apart with runs of spaces,
    # so a line with 3+ gaps-separated cells is a table row.
    out, table, para, carry = [], None, [], []

    def end_para():
        if para:
            out.append(" ".join(para))
            para.clear()

    def end_table():
        nonlocal table
        if table:
            if carry:
                table[-1][-1] += " " + " ".join(carry)
            out.append(table)
        table = None
        carry.clear()

    # Cap pages so a chat answer stays fast; briefs and answers come from the front of long manuals.
    max_pages = int(os.environ.get("COSMO_PDF_MAX_PAGES", "80") or 80)
    for page in list(PdfReader(path).pages)[:max_pages]:
        for line in page.extract_text(extraction_mode="layout").splitlines():
            stripped = line.strip()
            if not stripped or re.search(r"Page \d+$", stripped):
                continue
            cells = re.split(r"\s{2,}", stripped)

            if len(cells) == 2 and cells[0] in COVER:
                continue
            if HEADING.match(stripped):
                end_para(); end_table()
                out.append(stripped)
            elif len(cells) >= 3:
                end_para()
                if table is None:
                    table = [cells]
                elif cells != table[0]:  # header repeats on page 2
                    if carry:
                        cells[-1] = " ".join(carry) + " " + cells[-1]
                        carry.clear()
                    table.append(cells)
            elif table is not None and line.startswith(" " * 20):
                carry.append(stripped)
            else:
                end_table()
                para.append(stripped)
    end_para(); end_table()
    return out


def xlsx_blocks(path):
    """Stdlib .xlsx workbook reader extracting sheets and rows into table blocks."""
    out = []
    with zipfile.ZipFile(path, "r") as zf:
        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall(".//{*}si"):
                shared_strings.append("".join(t.text or "" for t in si.findall(".//{*}t")).strip())
        sheet_names = sorted(n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        for idx, name in enumerate(sheet_names, 1):
            out.append(f"{idx}. Sheet {idx}")
            sroot = ET.fromstring(zf.read(name))
            rows = []
            for row_el in sroot.findall(".//{*}row"):
                vals = []
                for c in row_el.findall("{*}c"):
                    t = c.attrib.get("t", "")
                    v_el = c.find("{*}v")
                    if t == "inlineStr":
                        is_el = c.find("{*}is")
                        vals.append("".join(x.text or "" for x in is_el.findall(".//{*}t")).strip() if is_el is not None else "")
                    elif v_el is None or v_el.text is None:
                        vals.append("")
                    elif t == "s":
                        si_idx = int(v_el.text)
                        vals.append(shared_strings[si_idx] if si_idx < len(shared_strings) else "")
                    else:
                        vals.append(v_el.text.strip())
                if any(vals):
                    rows.append(vals)
            if len(rows) >= 2:
                out.append(rows)
            else:
                for r in rows:
                    out.append(" ".join(r))
    return out
