"""Document rendering (ARCHITECTURE.md section 8): DOCX from versioned templates, then PDF.

Pure functions over a frozen field snapshot: no database access. The same snapshot always
renders the same document, so a confirmed document can be regenerated identically.
"""
from __future__ import annotations

import io
import os
import logging
import shutil
import subprocess
import sys
import tempfile
import threading
from decimal import Decimal
from pathlib import Path

import docx
from docx.document import Document as _Doc
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from docxtpl import DocxTemplate, InlineImage
from docx.shared import Mm

from services import calc, iso6346

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = ROOT / "templates"

# Current template version per document type. A document stores the version it was made with.
TEMPLATE_VERSIONS = {dt: 1 for dt in ("SC", "PI", "INV", "PL", "CL", "CTR", "PSIC", "F6", "F9", "COO")}

NUMBER_PLACEHOLDER = "Number on confirm"


def template_path(doc_type: str, version: int | None = None) -> Path:
    v = version or TEMPLATE_VERSIONS[doc_type]
    return TEMPLATE_DIR / f"{doc_type}_v{v}.docx"


# ---- formatting context -------------------------------------------------------------------------

def _plain(v) -> str:
    """Decimal text without exponent or trailing '.000' noise: '1046' -> '1046', '5.50' -> '5.5'."""
    if v in (None, ""):
        return ""
    d = Decimal(str(v))
    s = format(d.normalize(), "f")
    return s


def _dt(v):
    from datetime import date
    return date.fromisoformat(v) if v else None


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def _inline(lines: list[str]) -> str:
    """Address on one line the way the COO prints it: 'L1, L2 L3'."""
    if len(lines) >= 3:
        return f"{lines[0]}, {lines[1]} {' '.join(lines[2:])}"
    return ", ".join(lines)


def render_context(doc_type: str, snap: dict) -> dict:
    """Everything a template can use: the snapshot fields plus formatted derivatives."""
    c = dict(snap)
    lines = _lines(snap.get("buyer_address", ""))
    if lines:
        iec = snap.get("buyer_iec", "")
        c["buyer_address_lines"] = lines
        c["buyer_address_inline"] = _inline(lines)
        c["buyer_block"] = "\n".join(lines[:-1] + [f"{lines[-1]}  IEC : {iec}"])
        c["buyer_sc_block"] = "\n".join(lines[:-1] + [f"{lines[-1]}   GST-{snap.get('buyer_gst', '')}"])
    for n in ("sc_number", "pi_number", "invoice_number"):
        if n in snap:
            c[n] = snap[n] or NUMBER_PLACEHOLDER
    for n in ("doc_date", "etd", "sc_date"):
        d = _dt(snap.get(n))
        c[f"{n}_dot"], c[f"{n}_slash"] = calc.fmt_date(d, "dot"), calc.fmt_date(d, "slash")
    if snap.get("hs_code"):
        for style in ("plain", "dash", "dot"):
            c[f"hs_{style}"] = calc.fmt_hs(snap["hs_code"], style)
    if "total_net_kg" in snap:
        c["total_net_mt"] = calc.fmt_mt(snap["total_net_kg"])
        c["total_net_kg_3"] = f"{calc.D(snap['total_net_kg']):.3f}"
        c["total_net_kg_fmt"] = calc.fmt_kg(snap["total_net_kg"])
    if "total_gross_kg" in snap:
        c["total_gross_mt"] = calc.fmt_mt(snap["total_gross_kg"])
    for n in ("contract_value", "invoice_value", "unit_price", "advance_amount"):
        if snap.get(n):
            c[f"{n}_fmt"] = calc.fmt_money(snap[n])
    if snap.get("contract_qty_kg"):
        c["contract_qty_mt"] = _plain(calc.kg_to_mt(snap["contract_qty_kg"]))
    if snap.get("tolerance_pct"):
        c["tolerance_text"] = _plain(snap["tolerance_pct"])
    if "authorised_signatory" in snap:
        c["authorised_signatory_upper"] = snap["authorised_signatory"].upper()
    if "packing" in snap:
        c["packing_text"] = f"{snap['packing'].upper()} PACKING"
    if doc_type == "SC" or doc_type == "PI":
        c["packing_sentence"] = f"in {snap.get('packing', '')}. Loaded in {snap.get('container_size', '')}' Ft Containers."
    if "vessel" in snap:
        c["vessel_voyage"] = f"{snap['vessel']} {snap.get('voyage', '')}".strip()
    if doc_type == "PL":
        c["pl_rows"] = [{"no": iso6346.display(r["container_no"]), "seal": r["seal_no"], "ft": f"{r['size']}'",
                         "gross": calc.fmt_mt(r["gross_kg"]), "net": calc.fmt_mt(r["net_kg"]),
                         "lot": r.get("lot_no", "")} for r in snap.get("containers", [])]
    if doc_type == "PSIC":
        c["psic_rows"] = [{"sn": i, "desc": f"{snap['commodity_description']} HS CODE -{snap['hs_code']}",
                           "no": r["container_no"], "seal": r["seal_no"], "qty": calc.fmt_mt(r["net_kg"])}
                          for i, r in enumerate(snap.get("containers", []), 1)]
    if doc_type in ("CL", "PL") and "container_no" in snap:
        c["container_display"] = iso6346.display(snap["container_no"])
    if doc_type == "CTR":
        c["ctr_rows"] = [{"sn": r["sn"], "gross": _plain(r["gross_kg"]), "tare": _plain(r["tare_kg"]),
                          "net": _plain(r["net_kg"]), "packing": r.get("packing_type", "Bag")}
                         for r in snap.get("bags", [])]
        for n in ("bag_gross_total", "bag_tare_total", "bag_net_total"):
            c[n] = _plain(snap.get(n))
    return c


# ---- DOCX ---------------------------------------------------------------------------------------

def render_docx(doc_type: str, snap: dict, *, version: int | None = None,
                letterhead_path: str | Path | None = None) -> bytes:
    path = template_path(doc_type, version)
    if not path.exists():
        raise FileNotFoundError(f"Template not found: {path.name}")
    tpl = DocxTemplate(str(path))
    ctx = render_context(doc_type, snap)
    ctx["letterhead"] = (InlineImage(tpl, str(letterhead_path), width=Mm(55))
                         if letterhead_path and Path(letterhead_path).exists() else "")
    tpl.render(ctx, autoescape=True)  # values like 'A & B Pte Ltd' must be XML-escaped
    buf = io.BytesIO()
    tpl.save(buf)
    return buf.getvalue()


def _iter_blocks(parent):
    if isinstance(parent, _Doc):
        body = parent.element.body
    else:
        body = getattr(parent, "_tc", None)
        body = parent._element if body is None else body          # a header / footer
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, parent)
        elif child.tag == qn("w:tbl"):
            yield Table(child, parent)


def docx_text(data: bytes) -> str:
    """All visible text in reading order (paragraphs, then table rows), one block per line."""
    document = docx.Document(io.BytesIO(data))
    out: list[str] = []

    def walk(parent):
        for block in _iter_blocks(parent):
            if isinstance(block, Paragraph):
                if block.text.strip():
                    out.append(block.text)
            else:
                for row in block.rows:
                    seen, cells = set(), []
                    for cell in row.cells:
                        if cell._tc in seen:
                            continue
                        seen.add(cell._tc)
                        txt = " ".join(p.text for p in cell.paragraphs if p.text.strip())
                        if txt:
                            cells.append(txt)
                    if cells:
                        out.append(" | ".join(cells))

    walk(document)
    for section in document.sections:
        if not section.footer.is_linked_to_previous:
            walk(section.footer)                                   # company address block
    return "\n".join(out)


# ---- PDF ----------------------------------------------------------------------------------------

from services.errors import WorkflowError

log = logging.getLogger(__name__)


def find_soffice() -> str | None:
    for cand in (os.environ.get("SOFFICE_PATH"), shutil.which("soffice"), shutil.which("libreoffice"),
                 r"C:\Program Files\LibreOffice\program\soffice.exe"):
        if cand and Path(cand).exists():
            return cand
    return None


def docx_to_pdf(data: bytes) -> tuple[bytes, str]:
    """(pdf bytes, engine). LibreOffice (servers) or Microsoft Word (Windows PCs) keep the Word layout.
    If neither works this raises: a PDF without the layout must never reach a buyer. The plain-text
    ReportLab PDF exists only for fast tests (PDF_ENGINE=fallback)."""
    plain_ok = os.environ.get("PDF_ENGINE") == "fallback"
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / "doc.docx", Path(tmp) / "doc.pdf"
        src.write_bytes(data)
        soffice = find_soffice()
        if soffice:
            try:
                subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(src)],
                               check=True, timeout=90, capture_output=True,
                               env={**os.environ, "HOME": tmp})
                return out.read_bytes(), "libreoffice"
            except (subprocess.SubprocessError, OSError):
                log.warning("LibreOffice conversion failed", exc_info=True)
        if sys.platform == "win32" and not plain_ok:
            for attempt in (1, 2):              # Word can be busy on the first try
                try:
                    _word_to_pdf(src, out)
                    return out.read_bytes(), "word"
                except Exception:  # Word or pywin32 missing, or a COM error
                    log.warning("Microsoft Word conversion failed (attempt %s)", attempt, exc_info=True)
    if plain_ok:
        return _reportlab_pdf(docx_text(data)), "reportlab-fallback"
    raise WorkflowError("The PDF could not be made: Microsoft Word or LibreOffice is needed. "
                        "Run 'pip install -r requirements.txt', restart the app and try again.")


_WORD_LOCK = threading.Lock()


def _word_to_pdf(src: Path, out: Path) -> None:
    """Convert with a private, hidden Word instance (DispatchEx never touches documents the user has open)."""
    import pythoncom
    import win32com.client
    with _WORD_LOCK:
        pythoncom.CoInitialize()          # Streamlit runs each session on its own thread
        word = doc = None
        try:
            word = win32com.client.DispatchEx("Word.Application")
            word.Visible = False
            word.DisplayAlerts = 0
            doc = word.Documents.Open(str(src), ReadOnly=True, AddToRecentFiles=False)
            doc.ExportAsFixedFormat(str(out), 17)      # 17 = wdExportFormatPDF
        finally:
            if doc is not None:
                doc.Close(False)
            if word is not None:
                word.Quit()
            doc = word = None
            pythoncom.CoUninitialize()


def _reportlab_pdf(text: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 20 * mm
    cv.setFont("Helvetica", 9)
    plain = text.replace("\t", "    ").replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'")
    for raw in plain.splitlines() or [""]:
        line = raw.encode("latin-1", "replace").decode("latin-1")
        while True:
            chunk, line = line[:105], line[105:]
            if y < 18 * mm:
                cv.showPage()
                cv.setFont("Helvetica", 9)
                y = height - 20 * mm
            cv.drawString(18 * mm, y, chunk)
            y -= 4.6 * mm
            if not line:
                break
    cv.save()
    return buf.getvalue()


def render_pdf(doc_type: str, snap: dict, **kw) -> tuple[bytes, str]:
    return docx_to_pdf(render_docx(doc_type, snap, **kw))
