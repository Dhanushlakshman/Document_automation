"""Document generation and files. Pages call this through services only.

A document is generated from a frozen snapshot of the shipment data. Drafts may be regenerated;
confirmed documents are never touched again (an amendment creates a new revision)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Commodity, Document, FileObject, Party, Shipment, TemplateVersion
from services import render, snapshot, storage
from services.auth import CurrentUser, require_permission
from services.db import session_scope
from services.errors import WorkflowError
from services.shipments import visible_shipment

STEP_DOCS = {
    "contract": ("SC", "PI"),
    "invoice": ("INV", "PL"),
    "loading": ("PSIC", "CL", "CTR"),
    "forms": ("F6", "F9", "COO"),
}
STEPS = tuple(STEP_DOCS)
STEP_TITLES = {"contract": "Sales Contract + Proforma Invoice", "invoice": "Commercial Invoice + Packing List",
               "loading": "PSIC draft, Customs Letters, CTR", "forms": "Form 6, Form 9, Certificate of Origin"}
STEP_STATUS = {"contract": "Contract", "invoice": "Loading", "loading": "Awaiting B/L", "forms": "Complete"}
INVOICE_NUMBERED = {"INV", "PL", "F6", "F9", "COO"}   # PRD: these reuse the invoice number
DOC_NAMES = {"SC": "Sales Contract", "PI": "Proforma Invoice", "INV": "Commercial Invoice", "PL": "Packing List",
             "PSIC": "PSIC draft", "CL": "Customs Letter", "CTR": "Container Details (CTR)", "F6": "Form 6",
             "F9": "Form 9", "COO": "Certificate of Origin"}
INACTIVE = ("Superseded", "Void")


@dataclass(frozen=True)
class DocView:
    id: int
    doc_type: str
    sub_key: str
    number: str | None
    revision: int
    status: str
    doc_date: date | None
    has_pdf: bool

    @property
    def key(self) -> str:
        return snapshot.doc_key(self.doc_type, self.sub_key)

    @property
    def label(self) -> str:
        from services.numbering import with_revision
        return with_revision(self.number, self.revision) if self.number else "Number on confirm"

    @property
    def name(self) -> str:
        return DOC_NAMES[self.doc_type] + (f" {self.sub_key}" if self.sub_key else "")


def docview(d: Document) -> DocView:
    return DocView(d.id, d.doc_type, d.sub_key, d.number, d.revision, d.status, d.doc_date, d.pdf_file_id is not None)


def step_of(doc_type: str) -> str:
    return next(s for s, types in STEP_DOCS.items() if doc_type in types)


def step_keys(data: dict, step: str) -> list[tuple[str, str]]:
    """The (doc_type, sub_key) set a step must produce for this shipment."""
    if step != "loading":
        return [(t, "") for t in STEP_DOCS[step]]
    nos = [c["container_no"] for c in data["containers"]]
    keys = [("PSIC", "")] + [("CL", n) for n in nos]
    if data["packing"] == "Bags":
        keys += [("CTR", n) for n in nos]
    return keys


def current_documents(session: Session, tenant_id: int, shipment_id: int) -> dict[tuple[str, str], Document]:
    """Highest non-void, non-superseded revision per (doc_type, sub_key)."""
    rows = session.scalars(select(Document).where(
        Document.tenant_id == tenant_id, Document.shipment_id == shipment_id,
        Document.status.not_in(INACTIVE)).order_by(Document.revision)).all()
    out: dict[tuple[str, str], Document] = {}
    for d in rows:
        out[(d.doc_type, d.sub_key)] = d
    return out


def numbers_for(session: Session, tenant_id: int, shipment_id: int) -> dict[str, str]:
    """Numbers issued so far for this shipment, read from its confirmed documents."""
    rows = session.scalars(select(Document).where(
        Document.tenant_id == tenant_id, Document.shipment_id == shipment_id,
        Document.doc_type.in_(("SC", "PI", "INV")), Document.number.is_not(None), Document.status != "Void"
    ).order_by(Document.revision)).all()
    field = {"SC": "sc_number", "PI": "pi_number", "INV": "invoice_number"}
    out: dict[str, str] = {}
    for d in rows:
        out.setdefault(field[d.doc_type], d.number)
    return out


def number_for_doc(doc_type: str, numbers: dict[str, str]) -> str | None:
    if doc_type == "SC":
        return numbers.get("sc_number")
    if doc_type == "PI":
        return numbers.get("pi_number")
    if doc_type in INVOICE_NUMBERED:
        return numbers.get("invoice_number")
    return None


def file_name(doc_type: str, number: str | None, buyer: str, commodity: str, sub_key: str, ext: str,
              revision: int = 0) -> str:
    """<Buyer>_<Commodity>_<DocType>_<Number>[_RevN][_Container].ext
    e.g. EVERSHINE-METALS_REROLLABLE-STEEL-SCRAP_SC_SC2026-113.pdf"""
    def slug(text: str) -> str:
        return re.sub(r"[^A-Z0-9]+", "-", text.upper()).strip("-")[:40].rstrip("-")
    num = re.sub(r"[^A-Za-z0-9.-]+", "-", number or "DRAFT")
    sub = f"_{sub_key}" if sub_key else ""
    rev = f"_Rev{revision}" if revision else ""
    return f"{slug(buyer)}_{slug(commodity)}_{doc_type}_{num}{rev}{sub}.{ext}"


def commodity_of(session: Session, tenant_id: int, shipment_id: int) -> str:
    return session.scalar(select(Commodity.description).join(Shipment, Shipment.commodity_id == Commodity.id).where(
        Shipment.tenant_id == tenant_id, Commodity.tenant_id == tenant_id, Shipment.id == shipment_id)) or ""


def template_version_id(session: Session, tenant_id: int, doc_type: str) -> int:
    version = render.TEMPLATE_VERSIONS[doc_type]
    tv = session.scalar(select(TemplateVersion).where(
        TemplateVersion.tenant_id == tenant_id, TemplateVersion.doc_type == doc_type,
        TemplateVersion.version == version))
    if tv is None:
        path = render.template_path(doc_type, version)
        fo = FileObject(tenant_id=tenant_id, storage_key=f"templates/{path.name}", filename=path.name,
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest(), kind="upload")
        session.add(fo)
        session.flush()
        tv = TemplateVersion(tenant_id=tenant_id, doc_type=doc_type, version=version, file_id=fo.id, active=True)
        session.add(tv)
        session.flush()
    return tv.id


def store_files(session: Session, tenant_id: int, doc: Document, snap: dict, buyer: str) -> None:
    """Render DOCX + PDF from the snapshot and attach them to the document."""
    version = None
    if doc.template_version_id:
        version = session.scalar(select(TemplateVersion.version).where(TemplateVersion.id == doc.template_version_id))
    docx_bytes = render.render_docx(doc.doc_type, snap, version=version)
    pdf_bytes, _engine = render.docx_to_pdf(docx_bytes)
    commodity = commodity_of(session, tenant_id, doc.shipment_id)
    doc.file_id = storage.put(session, tenant_id, "generated",
                              file_name(doc.doc_type, doc.number, buyer, commodity, doc.sub_key, "docx", doc.revision), docx_bytes).id
    doc.pdf_file_id = storage.put(session, tenant_id, "generated",
                                  file_name(doc.doc_type, doc.number, buyer, commodity, doc.sub_key, "pdf", doc.revision), pdf_bytes).id


def generate(session: Session, tenant_id: int, sh: Shipment, step: str, doc_date: date | None = None,
             created_by: int | None = None) -> list[Document]:
    """Create or refresh the Draft documents of a step from live data. Internal: no permission check."""
    if step not in STEP_DOCS:
        raise WorkflowError(f"Unknown step '{step}'")
    existing = current_documents(session, tenant_id, sh.id)
    dd = doc_date or date.today()
    data = snapshot.build_data(session, tenant_id, sh.id, numbers=numbers_for(session, tenant_id, sh.id),
                               doc_date=dd)
    if step == "forms" and not data["bl_number"]:
        raise WorkflowError("Bill of Lading number is required before Forms 6, 9 and the Certificate of Origin")
    if step in ("invoice", "loading") and not data["containers"]:
        raise WorkflowError("Enter the containers first")
    keys = step_keys(data, step)
    buyer = session.scalar(select(Party.name).where(Party.tenant_id == tenant_id, Party.id == sh.buyer_id))
    for dt, sub in keys:
        cur = existing.get((dt, sub))
        if cur is not None and cur.status == "Confirmed":
            raise WorkflowError(f"{DOC_NAMES[dt]} is already confirmed; amend it to change it")
    out = []
    for dt, sub in keys:
        cur = existing.get((dt, sub))
        snap = snapshot.build_snapshot(data, dt, sub)
        if cur is None:
            prev = session.scalar(select(Document.revision).where(
                Document.tenant_id == tenant_id, Document.shipment_id == sh.id, Document.doc_type == dt,
                Document.sub_key == sub).order_by(Document.revision.desc()).limit(1))
            cur = Document(tenant_id=tenant_id, shipment_id=sh.id, doc_type=dt, sub_key=sub,
                           revision=0 if prev is None else prev + 1, created_by=created_by)
            session.add(cur)
        cur.field_snapshot = snap
        cur.doc_date = dd
        cur.status = "Draft"
        cur.template_version_id = template_version_id(session, tenant_id, dt)
        session.flush()
        store_files(session, tenant_id, cur, snap, buyer or "")
        out.append(cur)
    wanted = set(keys)
    for k, d in existing.items():           # e.g. a container was removed: its draft CL/CTR goes away
        if k[0] in STEP_DOCS[step] and k not in wanted and d.status in ("Draft", "Checked"):
            session.delete(d)
    session.flush()
    return out


# ---- reads --------------------------------------------------------------------------------------

def list_documents(user: CurrentUser, shipment_id: int, *, include_inactive: bool = True) -> list[DocView]:
    with session_scope() as s:
        visible_shipment(s, user, shipment_id)
        q = select(Document).where(Document.tenant_id == user.tenant_id, Document.shipment_id == shipment_id)
        if not include_inactive:
            q = q.where(Document.status.not_in(INACTIVE))
        return [docview(d) for d in s.scalars(q.order_by(Document.id))]


def get_file(user: CurrentUser, document_id: int, fmt: str = "pdf") -> tuple[str, bytes, str]:
    """(filename, bytes, mime) of a document the user may see."""
    if fmt not in ("pdf", "docx"):
        raise ValueError("fmt must be pdf or docx")
    with session_scope() as s:
        d = s.scalar(select(Document).where(Document.tenant_id == user.tenant_id, Document.id == document_id))
        if d is None:
            raise LookupError("Document not found")
        sh = visible_shipment(s, user, d.shipment_id)
        fid = d.pdf_file_id if fmt == "pdf" else d.file_id
        if fid is None:
            raise FileNotFoundError("No file generated yet")
        buyer = s.scalar(select(Party.name).where(Party.tenant_id == user.tenant_id, Party.id == sh.buyer_id))
        name = file_name(d.doc_type, d.number, buyer or "", commodity_of(s, user.tenant_id, sh.id), d.sub_key, fmt,
                         d.revision)
        mime = "application/pdf" if fmt == "pdf" else (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        return name, storage.read(s, user.tenant_id, fid), mime


def generate_step(user: CurrentUser, shipment_id: int, step: str, doc_date: date | None = None) -> list[DocView]:
    require_permission(user, "enter_data")
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        docs = generate(s, user.tenant_id, sh, step, doc_date, created_by=user.id)
        from services import audit
        audit.log(s, user.tenant_id, user.id, "documents.generate", "shipment", sh.id, None,
                  {"step": step, "documents": [snapshot.doc_key(d.doc_type, d.sub_key) for d in docs]})
        return [docview(d) for d in docs]
