"""Vetted questions: a fixed set of read-only queries the user can ask in plain words. No LLM, no generation.
A question that matches none of them returns None, and the page falls back to full-text search."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select

from db.models import Document, NumberSeries, Party, Shipment
from services import numbering
from services.auth import CurrentUser, can, require_permission
from services.db import session_scope
from services.shipments import view_of

SERIES_WORDS = {"sc": "SC", "contract": "SC", "sales": "SC", "pi": "PI", "proforma": "PI", "inv": "INV",
                "invoice": "INV"}


@dataclass(frozen=True)
class Answer:
    query: str                      # which vetted query ran
    summary: str
    rows: tuple[dict, ...] = field(default_factory=tuple)


def _visible(s, user: CurrentUser):
    rows = s.scalars(select(Shipment).where(Shipment.tenant_id == user.tenant_id).order_by(Shipment.id.desc())).all()
    return [sh for sh in rows if can(user, "fetch_any") or (can(user, "fetch_own") and sh.created_by == user.id)]


def last_issued_number(user: CurrentUser, series: str) -> Answer:
    require_permission(user, "ask")
    with session_scope() as s:
        row = s.scalar(select(NumberSeries).where(NumberSeries.tenant_id == user.tenant_id,
                                                  NumberSeries.series_code == series))
        if row is None:
            return Answer("last_issued_number", f"There is no {series} series.")
        last = numbering.last_issued(s, user.tenant_id, series)
        nxt = numbering.preview_next(s, user.tenant_id, series, count=1)
        return Answer("last_issued_number",
                      f"Last {series} number issued by this system: {last or 'none yet'}. "
                      f"Next: {nxt[0] if nxt else '-'}.",
                      ({"series": series, "last_issued": last or "", "next": nxt[0] if nxt else ""},))


def shipments_waiting_bl(user: CurrentUser) -> Answer:
    require_permission(user, "ask")
    with session_scope() as s:
        rows = [{"shipment": v.reference, "buyer": v.buyer_name, "status": v.status,
                 "vessel": f"{v.vessel} {v.voyage}".strip(), "etd": str(v.etd or "")}
                for v in (view_of(s, sh) for sh in _visible(s, user))
                if not v.bl_number and v.status in ("Loading", "Awaiting B/L")]
        return Answer("shipments_waiting_bl", f"{len(rows)} shipment(s) waiting for a B/L number.", tuple(rows))


def price_to_buyer(user: CurrentUser, buyer: str, on_date: date) -> Answer:
    """Unit price on the latest contract dated on or before `on_date` for the named buyer."""
    require_permission(user, "ask")
    with session_scope() as s:
        cands = [sh for sh in _visible(s, user) if sh.sc_date and sh.sc_date <= on_date]
        names = {p.id: p.name for p in s.scalars(select(Party).where(Party.tenant_id == user.tenant_id))}
        want = re.sub(r"\W+", "", buyer).lower()
        cands = [sh for sh in cands if want and want in re.sub(r"\W+", "", names.get(sh.buyer_id, "")).lower()]
        if not cands:
            return Answer("price_to_buyer", f"No contract found for '{buyer}' on or before {on_date:%d %b %Y}.")
        sh = max(cands, key=lambda x: (x.sc_date, x.id))
        sc = s.scalar(select(Document.number).where(Document.tenant_id == user.tenant_id,
                                                    Document.shipment_id == sh.id, Document.doc_type == "SC",
                                                    Document.status == "Confirmed"))
        return Answer("price_to_buyer",
                      f"{names[sh.buyer_id]}: {sh.currency} {sh.unit_price:,.2f} per MT "
                      f"(contract dated {sh.sc_date:%d %b %Y}{', ' + sc if sc else ''}).",
                      ({"buyer": names[sh.buyer_id], "unit_price": str(sh.unit_price), "currency": sh.currency,
                        "contract_date": str(sh.sc_date), "shipment": sh.reference, "sc_number": sc or ""},))


def find_documents(user: CurrentUser, number: str) -> Answer:
    require_permission(user, "ask")
    want = number.strip().upper()
    with session_scope() as s:
        ok = {sh.id: sh for sh in _visible(s, user)}
        rows = s.scalars(select(Document).where(Document.tenant_id == user.tenant_id,
                                                Document.number.is_not(None))).all()
        hits = [d for d in rows if d.shipment_id in ok and d.number.upper() == want]
        out = tuple({"document_id": d.id, "shipment_id": d.shipment_id, "type": d.doc_type, "number": d.number,
                     "revision": d.revision, "status": d.status, "shipment": ok[d.shipment_id].reference}
                    for d in sorted(hits, key=lambda d: (d.revision, d.id)))
        return Answer("find_documents", f"{len(out)} document(s) numbered {number}.", out)


_NUMBER = re.compile(r"\b((?:SC|PI)\d{4}-\d+|\d{4}-\d{2,})\b", re.I)
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{4})")


def _parse_date(t: str) -> date | None:
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(t, f).date()
        except ValueError:
            pass
    return None


def ask(user: CurrentUser, question: str) -> Answer | None:
    """Route a question to a vetted query, or None when none fits."""
    require_permission(user, "ask")
    q = (question or "").strip()
    low = q.lower()
    if re.search(r"\b(last|latest|previous|recent)\b.*\bnumber\b|\bnumber\b.*\b(last|latest)\b", low):
        for w, code in SERIES_WORDS.items():
            if re.search(rf"\b{w}\b", low):
                return last_issued_number(user, code)
    if re.search(r"\bwait\w*\b.*\b(b/?l|bill of lading)\b|\b(b/?l|bill of lading)\b.*\b(missing|pending|waiting)\b", low):
        return shipments_waiting_bl(user)
    m = re.search(r"\bprice\b.*?\b(?:to|for|of)\s+(.+?)\s+(?:on|as of|at)\s+(\S+)\s*\??$", q, re.I)
    if m and (d := _parse_date(m.group(2).rstrip("?."))):
        return price_to_buyer(user, m.group(1), d)
    m = _NUMBER.search(q)
    if m and re.search(r"\b(fetch|find|show|get|open)\b", low):
        return find_documents(user, m.group(1))
    return None
