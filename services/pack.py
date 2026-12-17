"""Shipment pack: one ZIP with every current document of a shipment (PDF + Word) and a manifest."""
from __future__ import annotations

import io
import zipfile

from sqlalchemy import select

from db.models import Document, Party
from services import documents, snapshot, storage
from services.auth import CurrentUser, can
from services.db import session_scope
from services.errors import WorkflowError
from services.shipments import visible_shipment


def build_pack(user: CurrentUser, shipment_id: int, *, include_drafts: bool = False) -> tuple[str, bytes]:
    """(filename, zip bytes). By default only Confirmed documents (the ones that carry numbers)."""
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        if not (can(user, "fetch_any") or can(user, "fetch_own")):
            raise WorkflowError("Your role cannot download documents")
        cur = documents.current_documents(s, user.tenant_id, sh.id)
        docs = [d for d in cur.values() if d.status == "Confirmed" or (include_drafts and d.file_id)]
        if not docs:
            raise WorkflowError("There are no confirmed documents to pack yet")
        buyer = s.scalar(select(Party.name).where(Party.tenant_id == user.tenant_id, Party.id == sh.buyer_id)) or ""
        buf = io.BytesIO()
        manifest = ["Shipment: " + sh.reference, "Buyer: " + buyer, ""]
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for d in sorted(docs, key=lambda d: (documents.STEPS.index(documents.step_of(d.doc_type)), d.doc_type,
                                                 d.sub_key)):
                for fmt, fid, folder in (("pdf", d.pdf_file_id, "PDF"), ("docx", d.file_id, "Word")):
                    if fid is None:
                        continue
                    name = documents.file_name(d.doc_type, d.number, buyer,
                                               documents.commodity_of(s, user.tenant_id, d.shipment_id),
                                               d.sub_key, fmt, d.revision)
                    z.writestr(f"{folder}/{name}", storage.read(s, user.tenant_id, fid))
                manifest.append(f"{d.doc_type:5} {d.sub_key:12} {d.number or 'DRAFT':14} Rev {d.revision}  {d.status}")
            z.writestr("MANIFEST.txt", "\n".join(manifest) + "\n")
        slug = "".join(ch if ch.isalnum() else "-" for ch in sh.reference).strip("-")
        from services import audit
        audit.log(s, user.tenant_id, user.id, "pack.download", "shipment", sh.id, None, {"documents": len(docs)})
        return f"Shipment-pack_{slug}.zip", buf.getvalue()
