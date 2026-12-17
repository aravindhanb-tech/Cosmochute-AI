"""Layer 3: engineering document parsing with IBM Docling, run locally.

  parse(data, filename, data_class) -> Parsed
    passages   reading-order text blocks (multi-column layout resolved), each with page number and bounding box
    tables     structured tables (columns + rows) with page and bounding box
    formulas   LaTeX for formula regions (Docling formula enrichment)
    engine     "docling" or "pypdf" (fallback when Docling is missing or fails)

Everything runs in this process; document bytes are never sent anywhere. Restricted files are parsed with the same local
pipeline (there is no cloud path to switch off). Docling downloads its layout / table / OCR / formula models once
(Hugging Face) unless COSMO_DOCLING_MODELS points at a local copy (air-gapped production); with that set, Hugging Face is
switched to offline mode.

Citations: page numbers are 1-based; bounding boxes are [left, top, right, bottom] in PDF points from the page's top-left.
"""
from __future__ import annotations

import io
import logging
import os
import threading
from dataclasses import asdict, dataclass, field
from typing import Any

log = logging.getLogger("cosmo.docparse")
_LOCK = threading.Lock()
_CONVERTER: dict[str, Any] = {}
DOCLING_TYPES = (".pdf", ".docx", ".pptx", ".xlsx", ".html", ".png", ".jpg", ".jpeg", ".tif", ".tiff")


@dataclass
class Passage:
    text: str
    page: int
    bbox: list[float] = field(default_factory=list)
    kind: str = "text"                       # text | heading | table | formula | list | caption
    section: str = ""


@dataclass
class Table:
    page: int
    bbox: list[float]
    columns: list[str]
    rows: list[list[str]]


@dataclass
class Parsed:
    engine: str
    pages: int
    passages: list[Passage] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    formulas: list[Passage] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def available() -> bool:
    try:
        import docling  # noqa: F401

        return os.getenv("COSMO_DOCLING", "on").lower() not in ("off", "0", "false", "no")
    except ImportError:
        return False


def _converter(ocr: bool, formulas: bool) -> Any:
    key = f"{ocr}:{formulas}"
    with _LOCK:
        if key in _CONVERTER:
            return _CONVERTER[key]
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        models = os.getenv("COSMO_DOCLING_MODELS", "").strip()
        if models:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
        opts = PdfPipelineOptions(artifacts_path=models or None)
        opts.do_table_structure = True
        opts.table_structure_options.do_cell_matching = True
        opts.do_ocr = ocr
        opts.do_formula_enrichment = formulas
        opts.generate_page_images = False
        conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
        _CONVERTER[key] = conv
        return conv


def _bbox(prov: Any, page_height: float) -> list[float]:
    b = getattr(prov, "bbox", None)
    if b is None:
        return []
    try:
        from docling_core.types.doc import CoordOrigin

        if getattr(b, "coord_origin", None) == CoordOrigin.BOTTOMLEFT and page_height:
            b = b.to_top_left_origin(page_height=page_height)
    except Exception:
        pass
    return [round(float(b.l), 2), round(float(b.t), 2), round(float(b.r), 2), round(float(b.b), 2)]


def _docling(data: bytes, filename: str) -> Parsed:
    from docling.datamodel.base_models import DocumentStream

    ocr = os.getenv("COSMO_DOCLING_OCR", "auto").lower()
    formulas = os.getenv("COSMO_DOCLING_FORMULAS", "on").lower() not in ("off", "0", "false", "no")
    conv = _converter(ocr in ("on", "auto", "1", "true"), formulas)
    res = conv.convert(DocumentStream(name=filename or "document.pdf", stream=io.BytesIO(data)), raises_on_error=True)
    doc = res.document
    heights = {int(no): float(getattr(getattr(p, "size", None), "height", 0) or 0) for no, p in (doc.pages or {}).items()}
    out = Parsed("docling", len(doc.pages or {}) or 1)
    section = ""
    from docling_core.types.doc import DocItemLabel, TableItem

    for item, _level in doc.iterate_items():
        prov = (getattr(item, "prov", None) or [None])[0]
        page = int(getattr(prov, "page_no", 0) or 0)
        box = _bbox(prov, heights.get(page, 0)) if prov else []
        label = getattr(item, "label", None)
        if isinstance(item, TableItem):
            grid = [[(c.text or "").strip() for c in row] for row in (item.data.grid or [])]
            if grid:
                cols, rows = grid[0], grid[1:]
                out.tables.append(Table(page, box, cols, rows))
                flat = "; ".join(" | ".join(r) for r in grid)[:1200]
                out.passages.append(Passage(flat, page, box, "table", section))
            continue
        text = (getattr(item, "text", "") or "").strip()
        if not text:
            continue
        if label in (DocItemLabel.SECTION_HEADER, DocItemLabel.TITLE):
            section = text[:120]
            out.passages.append(Passage(text, page, box, "heading", section))
        elif label == DocItemLabel.FORMULA:
            p = Passage(text, page, box, "formula", section)
            out.formulas.append(p)
            out.passages.append(p)
        else:
            kind = {DocItemLabel.LIST_ITEM: "list", DocItemLabel.CAPTION: "caption"}.get(label, "text")
            out.passages.append(Passage(text, page, box, kind, section))
    return out


def _pypdf(data: bytes) -> Parsed:
    from pypdf import PdfReader

    r = PdfReader(io.BytesIO(data))
    out = Parsed("pypdf", len(r.pages), note="layout, tables and formulas need Docling")
    for i, pg in enumerate(r.pages, 1):
        for block in [b.strip() for b in (pg.extract_text() or "").split("\n\n") if b.strip()]:
            out.passages.append(Passage(block, i))
    return out


def parse(data: bytes, filename: str = "document.pdf", data_class: str = "internal") -> Parsed:
    """Parse locally. Docling when available; the pypdf reader otherwise (PDF only)."""
    from backend.aios import observability as obs

    ext = os.path.splitext(filename.lower())[1]
    with obs.span("docparse.parse", obs.RETRIEVER, doc__ext=ext, doc__data_class=data_class, doc__bytes=len(data)) as sp:
        if available() and ext in DOCLING_TYPES:
            try:
                out = _docling(data, filename)
                sp.set_attribute("doc.engine", "docling")
                sp.set_attribute("doc.pages", out.pages)
                sp.set_attribute("doc.tables", len(out.tables))
                return out
            except Exception as e:                            # never lose the document: fall back, say why in the log
                log.warning("Docling could not parse %s (%s); using the basic reader", ext, type(e).__name__)
                sp.set_attribute("doc.fallback", type(e).__name__)
        if ext == ".pdf":
            out = _pypdf(data)
            sp.set_attribute("doc.engine", "pypdf")
            return out
        raise ValueError(f"{ext or 'this file type'} can't be read here")


def passages_for_citation(parsed: Parsed, doc_title: str) -> list[dict[str, Any]]:
    """Passages in the shape the SharePoint reader cites: text plus exact page and box provenance."""
    out = []
    for i, p in enumerate(parsed.passages):
        loc = f"p. {p.page}" if p.page else ""
        out.append({"text": p.text, "section": p.section or loc, "page": p.page, "bbox": p.bbox, "kind": p.kind,
                    "anchor": f"{doc_title}#page={p.page}" if p.page else doc_title, "idx": i})
    return out
