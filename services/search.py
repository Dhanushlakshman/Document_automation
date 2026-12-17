"""Full-text search over shipments and documents (SQLite FTS5). No LLM, no generation: it only finds
rows that already exist. Every query filters on tenant_id and on the caller's visibility."""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from db.models import Commodity, Document, Party, Shipment, ShipmentContainer
from services.auth import CurrentUser, can
from services.db import session_scope
from services.errors import ValidationError

_DOC_NAMES = {"SC": "Sales Contract", "PI": "Proforma Invoice", "INV": "Commercial Invoice",
              "PL": "Packing List", "PSIC": "Pre-Shipment Inspection Certificate", "CL": "Customs Letter",
              "CTR": "Container Details", "F6": "Form 6", "F9": "Form 9", "COO": "Certificate of Origin"}


def _flat(value) -> list[str]:
    if isinstance(value, dict):
        return [x for v in value.values() for x in _flat(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _flat(v)]
    return [] if value in (None, "") else [str(value)]


def reindex(session: Session, tenant_id: int, shipment_id: int) -> None:
    """Rebuild the index rows of one shipment (the shipment itself plus all its documents)."""
    session.execute(text("DELETE FROM search_index WHERE tenant_id = :t AND shipment_id = :s"),
                    {"t": tenant_id, "s": shipment_id})
    sh = session.scalar(select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.id == shipment_id))
    if sh is None:
        return
    buyer = session.scalar(select(Party.name).where(Party.tenant_id == tenant_id, Party.id == sh.buyer_id)) or ""
    com = session.scalar(select(Commodity.description).where(Commodity.tenant_id == tenant_id,
                                                              Commodity.id == sh.commodity_id)) or ""
    conts = session.scalars(select(ShipmentContainer).where(
        ShipmentContainer.tenant_id == tenant_id, ShipmentContainer.shipment_id == shipment_id)).all()
    cnos = " ".join(f"{c.container_no} {c.seal_no}" for c in conts)
    ins = text("INSERT INTO search_index (tenant_id, shipment_id, kind, ref, title, body) "
               "VALUES (:t, :s, :k, :r, :ti, :b)")
    session.execute(ins, {"t": tenant_id, "s": shipment_id, "k": "shipment", "r": str(shipment_id),
                          "ti": f"Shipment {sh.reference} ({sh.status})",
                          "b": " ".join([sh.reference, buyer, com, sh.vessel or "", sh.voyage or "",
                                         sh.booking_ref or "", sh.job_no or "", sh.bl_number or "",
                                         sh.port_of_loading or "", sh.port_of_discharge or "", cnos])})
    for d in session.scalars(select(Document).where(Document.tenant_id == tenant_id,
                                                    Document.shipment_id == shipment_id)):
        label = d.number or "draft"
        rev = f" Rev {d.revision}" if d.revision else ""
        sub = f" {d.sub_key}" if d.sub_key else ""
        session.execute(ins, {"t": tenant_id, "s": shipment_id, "k": "document", "r": str(d.id),
                              "ti": f"{_DOC_NAMES.get(d.doc_type, d.doc_type)}{sub} {label}{rev} [{d.status}]",
                              "b": " ".join([d.doc_type, label, buyer, sh.reference, d.status]
                                            + _flat(d.field_snapshot))})


def reindex_all(session: Session) -> int:
    """Rebuild the whole index (used after seeding and on app start). Returns the shipments indexed."""
    rows = session.execute(select(Shipment.tenant_id, Shipment.id)).all()
    for tid, sid in rows:
        reindex(session, tid, sid)
    return len(rows)


@dataclass(frozen=True)
class Hit:
    kind: str
    shipment_id: int
    ref: str
    title: str
    snippet: str


def _match_query(q: str) -> str:
    toks = re.findall(r"[\w][\w./-]*", q or "")
    toks = [t.replace('"', "") for t in toks][:12]
    if not toks:
        raise ValidationError("Type something to search for")
    return " AND ".join(f'"{t}"' for t in toks)


def search(user: CurrentUser, query: str, limit: int = 25) -> list[Hit]:
    if not (can(user, "fetch_any") or can(user, "fetch_own")):
        from services.auth import PermissionDenied
        raise PermissionDenied("Your role cannot search documents")
    match = _match_query(query)
    with session_scope() as s:
        rows = s.execute(text(
            "SELECT kind, shipment_id, ref, title, snippet(search_index, 5, '[', ']', ' ... ', 12) "
            "FROM search_index WHERE search_index MATCH :m AND tenant_id = :t ORDER BY rank LIMIT :n"),
            {"m": match, "t": user.tenant_id, "n": limit * 4}).all()
        if can(user, "fetch_any"):
            allowed = None
        else:
            allowed = set(s.scalars(select(Shipment.id).where(Shipment.tenant_id == user.tenant_id,
                                                              Shipment.created_by == user.id)))
        out = [Hit(k, int(sid), ref, title, snip) for k, sid, ref, title, snip in rows
               if allowed is None or int(sid) in allowed]
        return out[:limit]
