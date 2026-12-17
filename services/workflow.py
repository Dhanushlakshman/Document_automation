"""State machine and the Confirm transaction (ARCHITECTURE.md sections 7 and 11).

Document status:  Draft -> Checked -> Confirmed -> Superseded | Void.
Only this module changes a document's status. Numbers are issued here, inside confirm_scope().
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Document, NumberSeries, Party
from services import ai_review, audit, documents, numbering, render, rules, snapshot
from services.auth import CurrentUser, require_permission
from services.db import confirm_scope, session_scope
from services.documents import (STEP_DOCS, STEP_STATUS, STEPS, DocView, current_documents, docview,
                                number_for_doc, numbers_for, step_keys)
from services.errors import ChecksFailed, WorkflowError
from services.shipments import visible_shipment

ALLOWED = {
    "Draft": {"Checked", "Draft"},
    "Checked": {"Confirmed", "Draft"},
    "Confirmed": {"Superseded", "Void"},
    "Superseded": set(),
    "Void": set(),
}

_BASE_RULES = {
    "contract": {"contract_value", "advance", "sc_pi_consistency", "party_consistency", "commodity_consistency",
                 "required_fields", "dates", "number_sequence"},
    "invoice": {"invoice_value", "tolerance", "weight_totals", "gross_net", "container_count", "iso6346",
                "duplicates", "seals", "voyage_consistency"},
    "loading": {"ctr_arithmetic", "document_set"},
    "forms": {"bl_required"},
}


def rules_for(step: str) -> set[str]:
    """Cumulative: a later step re-checks everything an earlier step checked."""
    out: set[str] = set()
    for s in STEPS[:STEPS.index(step) + 1]:
        out |= _BASE_RULES[s]
    return out


def set_status(doc: Document, new: str) -> None:
    if new not in ALLOWED.get(doc.status, set()):
        raise WorkflowError(f"A {doc.status} document cannot become {new}")
    doc.status = new


@dataclass(frozen=True)
class StepReport:
    step: str
    results: tuple[rules.RuleResult, ...]

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results)


@dataclass(frozen=True)
class ConfirmResult:
    step: str
    numbers: dict[str, str]
    documents: tuple[DocView, ...]
    already_confirmed: bool = False


@dataclass(frozen=True)
class StepStatus:
    step: str
    title: str
    documents: tuple[DocView, ...]
    state: str            # empty | draft | checked | confirmed
    ready: bool           # earlier steps are confirmed


# ---- context ------------------------------------------------------------------------------------

def _context(session: Session, tenant_id: int, shipment_id: int, step: str, dd: date, *,
             numbers: dict[str, str] | None = None) -> tuple[dict, dict[str, dict], rules.CheckContext]:
    nums = numbers if numbers is not None else numbers_for(session, tenant_id, shipment_id)
    data = snapshot.build_data(session, tenant_id, shipment_id, numbers=nums, doc_date=dd)
    keys = step_keys(data, step)
    fresh = {snapshot.doc_key(dt, sub): snapshot.build_snapshot(data, dt, sub) for dt, sub in keys}
    stored: dict[str, dict] = {}
    cur = current_documents(session, tenant_id, shipment_id)
    for earlier in STEPS[:STEPS.index(step)]:
        for (dt, sub), d in cur.items():
            if dt in STEP_DOCS[earlier]:
                stored[snapshot.doc_key(dt, sub)] = d.field_snapshot
    expect = frozenset({"CL", "CTR"}) if step in ("loading", "forms") else frozenset()
    ctx = rules.CheckContext(data=data, docs={**stored, **fresh}, expect=expect)
    return data, fresh, ctx


def _step_docs(cur: dict, step: str) -> dict[tuple[str, str], Document]:
    return {k: d for k, d in cur.items() if k[0] in STEP_DOCS[step]}


def _prior_confirmed(session: Session, tenant_id: int, shipment_id: int, mine: dict) -> dict:
    """For each document being confirmed, the Confirmed revision it amends (if any)."""
    out = {}
    for k, d in mine.items():
        if d.revision > 0:
            old = session.scalar(select(Document).where(
                Document.tenant_id == tenant_id, Document.shipment_id == shipment_id,
                Document.doc_type == k[0], Document.sub_key == k[1], Document.status == "Confirmed",
                Document.revision < d.revision).order_by(Document.revision.desc()).limit(1))
            if old is not None:
                out[k] = old
    return out


def _earlier_confirmed(cur: dict, step: str) -> str | None:
    for earlier in STEPS[:STEPS.index(step)]:
        docs = _step_docs(cur, earlier)
        if not docs or any(d.status != "Confirmed" for d in docs.values()):
            return earlier
    return None


# ---- checks, submit -----------------------------------------------------------------------------

def check_step(user: CurrentUser, shipment_id: int, step: str, doc_date: date | None = None) -> StepReport:
    """Run Layer 1 against the live data without changing anything (the 'rule results' panel)."""
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        cur = current_documents(s, user.tenant_id, sh.id)
        dd = doc_date or next((d.doc_date for d in _step_docs(cur, step).values() if d.doc_date), date.today())
        _, _, ctx = _context(s, user.tenant_id, sh.id, step, dd)
        return StepReport(step, tuple(rules.run_all(ctx, only=rules_for(step))))


def submit_step(user: CurrentUser, shipment_id: int, step: str, doc_date: date | None = None) -> list[DocView]:
    """Clerk action: refresh the drafts from live data, run Layer 1, and mark them Checked."""
    require_permission(user, "enter_data")
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        docs = documents.generate(s, user.tenant_id, sh, step, doc_date, created_by=user.id)
        dd = docs[0].doc_date
        _, _, ctx = _context(s, user.tenant_id, sh.id, step, dd)
        results = rules.run_all(ctx, only=rules_for(step))
        if rules.failures(results):
            s.commit()  # keep the refreshed drafts; they stay Draft
            raise ChecksFailed(results)
        for d in docs:
            set_status(d, "Checked")
        audit.log(s, user.tenant_id, user.id, "workflow.submit", "shipment", sh.id, None,
                  {"step": step, "documents": [snapshot.doc_key(d.doc_type, d.sub_key) for d in docs]})
        ai_review.review_in_session(s, user, sh, step)      # advisory notes; they never block anything
        return [docview(d) for d in docs]


# ---- confirm ------------------------------------------------------------------------------------

def confirm_step(user: CurrentUser, shipment_id: int, step: str, doc_date: date | None = None) -> ConfirmResult:
    """The Confirm transaction: re-check, issue numbers, freeze snapshots, render files, lock.

    Idempotent (a second call returns the first result) and atomic: if anything fails, no number is
    consumed and no document changes."""
    require_permission(user, "confirm")
    tid = user.tenant_id
    with confirm_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        cur = current_documents(s, tid, sh.id)
        blocked_by = _earlier_confirmed(cur, step)
        mine = _step_docs(cur, step)
        if mine and all(d.status == "Confirmed" for d in mine.values()):
            return ConfirmResult(step, numbers_for(s, tid, sh.id), tuple(docview(d) for d in mine.values()), True)
        if blocked_by:
            raise WorkflowError(f"Confirm the '{blocked_by}' documents first")
        if not mine:
            raise WorkflowError("Generate and submit the documents first")
        if any(d.status != "Checked" for d in mine.values()):
            raise WorkflowError("Submit the documents for confirmation first (they are still drafts)")

        dd = next(iter(mine.values())).doc_date or date.today()
        prior = _prior_confirmed(s, tid, sh.id, mine)      # non-empty: this confirms an amendment
        amending = bool(prior)
        existing_numbers = numbers_for(s, tid, sh.id)
        data, fresh, ctx = _context(s, tid, sh.id, step, dd, numbers=existing_numbers)
        if set(fresh) != {snapshot.doc_key(*k) for k in mine}:
            raise WorkflowError("The shipment changed since it was submitted; submit again")
        for k, d in mine.items():
            if d.field_snapshot != fresh[snapshot.doc_key(*k)]:
                raise WorkflowError("The shipment data changed since it was submitted; submit again")

        series = None if amending else {"contract": "SC", "invoice": "INV"}.get(step)
        if series:
            base = s.scalar(select(NumberSeries).where(
                NumberSeries.tenant_id == tid, NumberSeries.series_code == series))
            nxt, _pk = numbering._next_seq(base, dd)
            ctx.number_check = (nxt - 1, nxt)
        results = rules.run_all(ctx, only=rules_for(step))
        if rules.failures(results):
            raise ChecksFailed(results)

        new_numbers: dict[str, str] = {}
        if amending:
            pass                                        # an amendment keeps its numbers
        elif step == "contract":
            ids = {dt: mine[(dt, "")].id for dt in ("SC", "PI")}
            issued = numbering.issue_numbers(s, tid, "SC", on_date=dd, issued_by=user.id, document_ids=ids)
            new_numbers = {"sc_number": issued["SC"].number, "pi_number": issued["PI"].number}
        elif step == "invoice":
            issued = numbering.issue_numbers(s, tid, "INV", on_date=dd, issued_by=user.id,
                                             document_ids={"INV": mine[("INV", "")].id})
            new_numbers = {"invoice_number": issued["INV"].number}
        all_numbers = {**existing_numbers, **new_numbers}

        data = snapshot.build_data(s, tid, sh.id, numbers=all_numbers, doc_date=dd)
        buyer = s.scalar(select(Party.name).where(Party.tenant_id == tid, Party.id == sh.buyer_id)) or ""
        final: dict[str, dict] = {}
        now = datetime.now(timezone.utc)
        for (dt, sub), d in mine.items():
            snap = snapshot.build_snapshot(data, dt, sub)
            final[snapshot.doc_key(dt, sub)] = snap
            d.number = number_for_doc(dt, all_numbers)
            d.field_snapshot = snap
            d.doc_date = dd
            documents.store_files(s, tid, d, snap, buyer)
            set_status(d, "Confirmed")
            d.confirmed_by, d.confirmed_at = user.id, now
        for old in prior.values():                      # the amended revision replaces the earlier one
            set_status(old, "Superseded")
        s.flush()
        # the frozen documents themselves must still satisfy Layer 1
        ctx.docs = {**{k: v for k, v in ctx.docs.items() if k not in final}, **final}
        ctx.data = data
        ctx.number_check = None
        post = rules.run_all(ctx, only=rules_for(step))
        if rules.failures(post):
            raise ChecksFailed(post)
        sh.status = STEP_STATUS[step]
        audit.log(s, tid, user.id, "workflow.confirm", "shipment", sh.id, None,
                  {"step": step, "numbers": new_numbers, "amendment": amending,
                   "documents": [f"{snapshot.doc_key(*k)}={d.number}" for k, d in mine.items()]})
        return ConfirmResult(step, all_numbers, tuple(docview(d) for d in mine.values()))


# ---- status for the UI --------------------------------------------------------------------------

def step_statuses(user: CurrentUser, shipment_id: int) -> list[StepStatus]:
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        cur = current_documents(s, user.tenant_id, sh.id)
        out = []
        for step in STEPS:
            docs = _step_docs(cur, step)
            states = {d.status for d in docs.values()}
            state = ("empty" if not docs else "confirmed" if states == {"Confirmed"}
                     else "checked" if states == {"Checked"} else "draft")
            out.append(StepStatus(step, documents.STEP_TITLES[step], tuple(docview(d) for d in docs.values()),
                                  state, _earlier_confirmed(cur, step) is None))
        return out


# ---- amendments and void --------------------------------------------------------------------------

def _need_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise WorkflowError("Give a reason (at least 5 characters)")
    return reason


def amendment_impact(user: CurrentUser, shipment_id: int, from_step: str) -> list[DocView]:
    """Documents that an amendment starting at `from_step` would re-open (confirmed ones from that step on)."""
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        cur = current_documents(s, user.tenant_id, sh.id)
        out = []
        for step in STEPS[STEPS.index(from_step):]:
            out += [docview(d) for d in _step_docs(cur, step).values() if d.status == "Confirmed"]
        return out


def amend(user: CurrentUser, shipment_id: int, from_step: str, reason: str) -> list[DocView]:
    """Open a new revision (Draft) of every confirmed document from `from_step` onwards.

    Numbers are kept (the label becomes 'Rev N'); the old revisions stay Confirmed until the new
    ones are confirmed, then become Superseded."""
    require_permission(user, "request_corrections")
    reason = _need_reason(reason)
    if from_step not in STEPS:
        raise WorkflowError(f"Unknown step '{from_step}'")
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        cur = current_documents(s, user.tenant_id, sh.id)
        if not any(d.status == "Confirmed" for d in _step_docs(cur, from_step).values()):
            raise WorkflowError("There is nothing confirmed in that step to amend")
        new = []
        for step in STEPS[STEPS.index(from_step):]:
            for (dt, sub), d in _step_docs(cur, step).items():
                if d.status != "Confirmed":
                    continue
                rev = Document(tenant_id=user.tenant_id, shipment_id=sh.id, doc_type=dt, sub_key=sub,
                               revision=d.revision + 1, number=d.number, status="Draft", doc_date=d.doc_date,
                               field_snapshot=d.field_snapshot, template_version_id=d.template_version_id,
                               file_id=d.file_id, pdf_file_id=d.pdf_file_id, created_by=user.id)
                s.add(rev)
                new.append(rev)
        s.flush()
        audit.log(s, user.tenant_id, user.id, "workflow.amend", "shipment", sh.id, None,
                  {"from_step": from_step, "reason": reason,
                   "documents": [f"{snapshot.doc_key(d.doc_type, d.sub_key)} Rev {d.revision}" for d in new]})
        return [docview(d) for d in new]


def void_document(user: CurrentUser, shipment_id: int, document_id: int, reason: str) -> list[DocView]:
    """Retire a confirmed document and the rest of its step (they share numbers and totals).

    Numbers are never reused. Later steps must be voided first."""
    require_permission(user, "confirm")
    reason = _need_reason(reason)
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        d = s.scalar(select(Document).where(Document.tenant_id == user.tenant_id, Document.shipment_id == sh.id,
                                            Document.id == document_id))
        if d is None:
            raise LookupError("Document not found")
        cur = current_documents(s, user.tenant_id, sh.id)
        if cur.get((d.doc_type, d.sub_key)) is not d or d.status != "Confirmed":
            raise WorkflowError("Only the current confirmed revision can be voided")
        step = documents.step_of(d.doc_type)
        for later in STEPS[STEPS.index(step) + 1:]:
            if any(x.status == "Confirmed" for x in _step_docs(cur, later).values()):
                raise WorkflowError(f"Void the confirmed {later} documents first")
        voided = [x for x in _step_docs(cur, step).values() if x.status == "Confirmed"]
        for x in voided:
            set_status(x, "Void")
        sh.status = STEP_STATUS[STEPS[STEPS.index(step) - 1]] if step != STEPS[0] else "Draft"
        audit.log(s, user.tenant_id, user.id, "document.void", "shipment", sh.id, {"status": "Confirmed"},
                  {"status": "Void", "reason": reason, "step": step,
                   "documents": [f"{snapshot.doc_key(x.doc_type, x.sub_key)}={x.number}" for x in voided]})
        return [docview(x) for x in voided]
