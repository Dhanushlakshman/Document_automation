"""Layer 2 review: advisory notes beside the hard Layer 1 rules. Never blocks Submit or Confirm.

This MVP ships a deterministic reviewer (plain rules over saved data, no LLM and no network). The
Reviewer interface is the plug-in point: a model-based reviewer could be added to REVIEWERS later and
would still only *propose* notes that a person accepts or dismisses (CLAUDE.md rule 3)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol

from sqlalchemy import select

from db.models import AiNote, Commodity, Document, Shipment
from services import audit, calc, documents, storage
from services.auth import CurrentUser, can, require_permission
from services.db import session_scope
from services.errors import ValidationError, WorkflowError
from services.shipments import ShipmentView, view_of, visible_shipment


@dataclass(frozen=True)
class Note:
    code: str
    message: str
    doc_type: str          # which document the note belongs to (the current one of the step)


@dataclass
class ReviewInput:
    shipment: ShipmentView
    hs_code: str
    others: list[ShipmentView] = field(default_factory=list)   # earlier shipments, same buyer and commodity
    booking_commodity: str = ""


class Reviewer(Protocol):
    name: str

    def review(self, data: ReviewInput, step: str) -> list[Note]: ...


# metal word -> HS headings that fit it
_METALS = {"ALUMIN": ("7602",), "COPPER": ("7404",), "NICKEL": ("7503",), "ZINC": ("7902",), "TIN ": ("8002",),
           "LEAD": ("7802",), "STEEL": ("7204",), "IRON": ("7204",), "STAINLESS": ("7204",)}
_MAX_PER_CONTAINER = {"20": Decimal("26000"), "40": Decimal("26000")}      # fallback when no booking limit


class RuleBasedReviewer:
    name = "rules-v1"

    def review(self, d: ReviewInput, step: str) -> list[Note]:
        sh, out = d.shipment, []
        if step == "contract":
            out += self._price(d)
            out += self._payment_amount(sh)
            out += self._hs_vs_description(sh, d.hs_code)
        if step in ("invoice", "loading"):
            out += self._container_weight(sh)
            out += self._booking_commodity(d)
            out += self._booking_dates(sh)
        return out

    @staticmethod
    def _price(d: ReviewInput) -> list[Note]:
        prices = [o.unit_price for o in d.others if o.unit_price]
        if not prices:
            return []
        ref = sum(prices, Decimal("0")) / len(prices)
        dev = abs(d.shipment.unit_price - ref) / ref * 100
        if dev > 20:
            return [Note("price_deviation",
                         f"Unit price {d.shipment.currency} {d.shipment.unit_price:,.2f} is {dev:.0f}% away from the "
                         f"average of earlier contracts for this buyer and commodity ({ref:,.2f}). "
                         f"Check it is not a copy of a different material's price.", "SC")]
        return []

    @staticmethod
    def _payment_amount(sh: ShipmentView) -> list[Note]:
        amounts = [Decimal(a.replace(",", "")) for a in re.findall(r"USD\s*([\d,]+(?:\.\d+)?)", sh.payment_terms or "")]
        ok = {sh.contract_value, sh.advance_amount} - {None}
        bad = [a for a in amounts if a not in ok]
        if bad:
            return [Note("payment_amount",
                         "Payment terms quote " + ", ".join(f"USD {a:,.2f}" for a in bad) + " but the contract value is "
                         f"USD {sh.contract_value:,.2f}" + (f" and the advance is USD {sh.advance_amount:,.2f}"
                                                            if sh.advance_amount else "") + ".", "SC")]
        return []

    @staticmethod
    def _hs_vs_description(sh: ShipmentView, hs: str) -> list[Note]:
        desc = (sh.commodity or "").upper() + " "
        for word, headings in _METALS.items():
            if word in desc and hs and not any(hs.startswith(h) for h in headings):
                return [Note("hs_description",
                             f"The description mentions {word.strip().lower()} but HS code {hs} is not in "
                             f"heading {'/'.join(headings)}. Check the commodity master.", "SC")]
        return []

    @staticmethod
    def _container_weight(sh: ShipmentView) -> list[Note]:
        out = []
        for c in sh.containers:
            limit = sh.weight_limit_kg or _MAX_PER_CONTAINER.get(c.size)
            if limit and c.net_kg > limit:
                out.append(Note("weight_limit",
                                f"Container {c.container_no}: net {c.net_kg:,.0f} kg is above the "
                                f"{limit:,.0f} kg limit "
                                f"({'on the booking' if sh.weight_limit_kg else 'default for the size'}).", "PL"))
        return out

    @staticmethod
    def _booking_commodity(d: ReviewInput) -> list[Note]:
        bc = re.sub(r"[^A-Z0-9]+", "", d.booking_commodity.upper())
        mine = re.sub(r"[^A-Z0-9]+", "", d.shipment.commodity.upper())
        if not bc or not mine:
            return []
        stems = {w for w in re.findall(r"[A-Z]{4,}", d.shipment.commodity.upper())}
        if not any(s[:5] in bc for s in stems):
            return [Note("booking_commodity",
                         f"The booking lists the cargo as '{d.booking_commodity}' but the contract says "
                         f"'{d.shipment.commodity}'. Ask the forwarder to correct the booking if it is wrong.", "INV")]
        return []

    @staticmethod
    def _booking_dates(sh: ShipmentView) -> list[Note]:
        issue, job = sh.booking_issue_date, sh.booking_date
        out = []
        if issue and job and abs((job - issue).days) > 30:
            out.append(Note("booking_dates",
                            f"The booking was issued on {issue:%d/%m/%Y} but its job date is {job:%d/%m/%Y}. "
                            f"One of them is probably a typing error.", "INV"))
        if sh.etd and job and sh.etd < job:
            out.append(Note("booking_etd", f"ETD {sh.etd:%d/%m/%Y} is before the booking job date {job:%d/%m/%Y}.",
                            "INV"))
        return out


REVIEWERS: list[Reviewer] = [RuleBasedReviewer()]


# ---- service ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class NoteView:
    id: int
    document_id: int
    doc_label: str
    message: str
    status: str


def _input(s, user: CurrentUser, sh: Shipment) -> ReviewInput:
    view = view_of(s, sh)
    com = s.scalar(select(Commodity).where(Commodity.tenant_id == user.tenant_id, Commodity.id == sh.commodity_id))
    others = [view_of(s, o) for o in s.scalars(select(Shipment).where(
        Shipment.tenant_id == user.tenant_id, Shipment.buyer_id == sh.buyer_id,
        Shipment.commodity_id == sh.commodity_id, Shipment.id != sh.id))]
    booking_text = ""
    if sh.booking_file_id:
        from services import extract
        try:
            booking_text = extract.extract_booking(storage.read(s, user.tenant_id, sh.booking_file_id)
                                                   )["fields"].get("booking_commodity", "")
        except (ValidationError, FileNotFoundError):
            booking_text = ""
    return ReviewInput(view, com.hs_code if com else "", others, booking_text)


def review_step(user: CurrentUser, shipment_id: int, step: str) -> list[NoteView]:
    """Run every reviewer for a step and record new notes (never duplicates). Advisory only."""
    if not (can(user, "enter_data") or can(user, "confirm")):
        require_permission(user, "enter_data")
    if step not in documents.STEP_DOCS:
        raise WorkflowError(f"Unknown step '{step}'")
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        notes = [n for r in REVIEWERS for n in r.review(_input(s, user, sh), step)]
        return _store(s, user, sh, step, notes)


def review_in_session(s, user: CurrentUser, sh: Shipment, step: str) -> list[NoteView]:
    """Same as review_step inside a caller's transaction (used by Submit)."""
    notes = [n for r in REVIEWERS for n in r.review(_input(s, user, sh), step)]
    return _store(s, user, sh, step, notes)


def _store(s, user: CurrentUser, sh: Shipment, step: str, notes: list[Note]) -> list[NoteView]:
    cur = documents.current_documents(s, user.tenant_id, sh.id)
    step_docs = {k[0]: d for k, d in cur.items() if k[0] in documents.STEP_DOCS[step]}
    if not step_docs:
        return []
    out = []
    for n in notes:
        doc = step_docs.get(n.doc_type) or next(iter(step_docs.values()))
        text = f"[{n.code}] {n.message}"
        row = s.scalar(select(AiNote).where(AiNote.tenant_id == user.tenant_id, AiNote.document_id == doc.id,
                                            AiNote.message == text))
        if row is None:
            row = AiNote(tenant_id=user.tenant_id, document_id=doc.id, message=text, status="open")
            s.add(row)
            s.flush()
            audit.log(s, user.tenant_id, user.id, "review.note", "document", doc.id, None, {"message": text})
        out.append(NoteView(row.id, doc.id, f"{doc.doc_type} {doc.number or 'draft'}", row.message, row.status))
    return out


def list_notes(user: CurrentUser, shipment_id: int, *, include_resolved: bool = True) -> list[NoteView]:
    with session_scope() as s:
        visible_shipment(s, user, shipment_id)
        rows = s.execute(select(AiNote, Document).join(Document, Document.id == AiNote.document_id).where(
            AiNote.tenant_id == user.tenant_id, Document.tenant_id == user.tenant_id,
            Document.shipment_id == shipment_id).order_by(AiNote.id)).all()
        return [NoteView(n.id, d.id, f"{d.doc_type} {d.number or 'draft'}", n.message, n.status)
                for n, d in rows if include_resolved or n.status == "open"]


def resolve_note(user: CurrentUser, note_id: int, decision: str) -> NoteView:
    """A person accepts (agrees; will fix) or dismisses (not a problem) a note. Changes no document."""
    if decision not in ("accepted", "dismissed"):
        raise ValidationError("decision must be accepted or dismissed")
    if not (can(user, "enter_data") or can(user, "confirm")):
        require_permission(user, "enter_data")
    with session_scope() as s:
        n = s.scalar(select(AiNote).where(AiNote.tenant_id == user.tenant_id, AiNote.id == note_id))
        if n is None:
            raise LookupError("Note not found")
        d = s.scalar(select(Document).where(Document.tenant_id == user.tenant_id, Document.id == n.document_id))
        visible_shipment(s, user, d.shipment_id)
        before = n.status
        n.status, n.resolved_by = decision, user.id
        s.flush()
        audit.log(s, user.tenant_id, user.id, "review.resolve", "document", d.id, {"status": before},
                  {"status": decision, "note": n.message})
        return NoteView(n.id, d.id, f"{d.doc_type} {d.number or 'draft'}", n.message, n.status)
