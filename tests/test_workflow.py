"""Stage 4: generate -> submit -> confirm for the contract step (SC + PI)."""
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import docx
import pytest
from sqlalchemy import func, select

from db.models import (AppUser, AuditLog, Commodity, Document, NumberIssue, NumberSeries, Party, Shipment,
                       Tenant)
from helpers import login, shipment_id
from services import auth, documents, render, shipments, workflow
from services.auth import PermissionDenied
from services.db import session_scope
from services.errors import ChecksFailed, ValidationError, WorkflowError

DD = date(2026, 10, 19)


@pytest.fixture()
def sid(db_url):
    return shipment_id()


def docs_of(user, sid):
    return {d.doc_type: d for d in documents.list_documents(user, sid)}


def count(model, **where):
    with session_scope() as s:
        q = select(func.count()).select_from(model)
        for k, v in where.items():
            q = q.where(getattr(model, k) == v)
        return s.scalar(q)


def series_value(code):
    with session_scope() as s:
        return s.scalar(select(NumberSeries.current_value).where(NumberSeries.series_code == code))


# ---- generate -----------------------------------------------------------------------------------

def test_generate_creates_draft_sc_and_pi_with_files_and_no_number(sid):
    clerk = login("Clerk")
    out = documents.generate_step(clerk, sid, "contract", DD)
    assert [d.doc_type for d in out] == ["SC", "PI"]
    for d in out:
        assert d.status == "Draft" and d.number is None and d.label == "Number on confirm" and d.has_pdf
    name, data, mime = documents.get_file(clerk, out[0].id, "docx")
    assert name == "EVERSHINE-METALS_REROLLABLE-STEEL-SCRAP_SC_DRAFT.docx"
    text = render.docx_text(data)
    assert "CONTRACT NO:\tNumber on confirm" in text and "EVERSHINE METALS" in text and "USD 21,600.00" in text
    assert documents.get_file(clerk, out[0].id, "pdf")[1][:5] == b"%PDF-"
    assert count(Document) == 2 and series_value("SC") == 112          # nothing issued yet


def test_regenerating_a_draft_replaces_it_instead_of_duplicating(sid):
    clerk = login("Clerk")
    documents.generate_step(clerk, sid, "contract", DD)
    documents.generate_step(clerk, sid, "contract", DD)
    assert count(Document) == 2


def test_template_version_is_recorded_on_the_document(sid):
    documents.generate_step(login("Clerk"), sid, "contract", DD)
    with session_scope() as s:
        from db.models import TemplateVersion
        d = s.scalar(select(Document).where(Document.doc_type == "SC"))
        tv = s.get(TemplateVersion, d.template_version_id)
        assert (tv.doc_type, tv.version) == ("SC", 1)


def test_only_roles_with_enter_data_can_generate(sid):
    for role in ("Owner",):
        with pytest.raises(PermissionDenied):
            documents.generate_step(login(role), sid, "contract", DD)


# ---- submit and confirm ---------------------------------------------------------------------------

def test_confirm_requires_submission_first(sid):
    documents.generate_step(login("Clerk"), sid, "contract", DD)
    with pytest.raises(WorkflowError, match="Submit"):
        workflow.confirm_step(login("Manager"), sid, "contract", DD)
    assert series_value("SC") == 112


def test_clerk_can_submit_but_not_confirm(sid):
    clerk = login("Clerk")
    docs = workflow.submit_step(clerk, sid, "contract", DD)
    assert {d.status for d in docs} == {"Checked"}
    with pytest.raises(PermissionDenied):
        workflow.confirm_step(clerk, sid, "contract", DD)
    assert series_value("SC") == 112


def test_manager_confirm_issues_sc_and_pi_numbers(sid):
    workflow.submit_step(login("Clerk"), sid, "contract", DD)
    mgr = login("Manager")
    res = workflow.confirm_step(mgr, sid, "contract", DD)
    assert res.numbers == {"sc_number": "SC2026-113", "pi_number": "PI2026-113"}
    d = docs_of(mgr, sid)
    assert d["SC"].number == "SC2026-113" and d["PI"].number == "PI2026-113"
    assert {x.status for x in d.values()} == {"Confirmed"}
    assert series_value("SC") == 113 and series_value("PI") == 113
    name, pdf, _ = documents.get_file(mgr, d["SC"].id, "pdf")
    assert name == "EVERSHINE-METALS_REROLLABLE-STEEL-SCRAP_SC_SC2026-113.pdf" and pdf[:5] == b"%PDF-"
    text = render.docx_text(documents.get_file(mgr, d["PI"].id, "docx")[1])
    assert "NO: PI2026-113" in " ".join(text.split())
    with session_scope() as s:
        sh = s.scalar(select(Shipment))
        assert sh.status == "Contract"
        sc = s.scalar(select(Document).where(Document.doc_type == "SC"))
        assert sc.field_snapshot["sc_number"] == "SC2026-113" and sc.confirmed_by is not None
        issues = s.scalars(select(NumberIssue).order_by(NumberIssue.series)).all()
        assert [(i.series, i.number, i.document_id is not None) for i in issues] == [
            ("PI", "PI2026-113", True), ("SC", "SC2026-113", True)]
        acts = [a.action for a in s.scalars(select(AuditLog).order_by(AuditLog.id))]
        assert "workflow.submit" in acts and "workflow.confirm" in acts
        confirm = s.scalar(select(AuditLog).where(AuditLog.action == "workflow.confirm"))
        assert confirm.after["numbers"] == {"sc_number": "SC2026-113", "pi_number": "PI2026-113"}
        assert confirm.user_id is not None and confirm.tenant_id == sh.tenant_id


def test_owner_may_confirm_but_not_edit(sid):
    workflow.submit_step(login("Clerk"), sid, "contract", DD)
    res = workflow.confirm_step(login("Owner"), sid, "contract", DD)       # PRD: the Owner can confirm
    assert res.numbers["sc_number"] == "SC2026-113"
    with pytest.raises(PermissionDenied):
        shipments.update_contract(login("Owner"), sid, unit_price="410")


def test_confirm_is_idempotent(sid):
    workflow.submit_step(login("Clerk"), sid, "contract", DD)
    mgr = login("Manager")
    first = workflow.confirm_step(mgr, sid, "contract", DD)
    again = workflow.confirm_step(mgr, sid, "contract", DD)
    assert again.already_confirmed and again.numbers == first.numbers
    assert count(NumberIssue) == 2 and series_value("SC") == 113


def test_two_managers_confirming_at_once_issue_one_number_set(sid):
    workflow.submit_step(login("Clerk"), sid, "contract", DD)
    mgr, owner = login("Manager"), login("Owner")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda u: workflow.confirm_step(u, sid, "contract", DD), (mgr, owner)))
    assert {r.numbers["sc_number"] for r in results} == {"SC2026-113"}
    assert sorted(r.already_confirmed for r in results) == [False, True]
    assert count(NumberIssue) == 2 and series_value("SC") == 113


def test_confirmed_documents_are_locked_everywhere(sid):
    clerk = login("Clerk")
    workflow.submit_step(clerk, sid, "contract", DD)
    workflow.confirm_step(login("Manager"), sid, "contract", DD)
    with pytest.raises(WorkflowError, match="already confirmed"):
        documents.generate_step(clerk, sid, "contract", DD)
    with pytest.raises(WorkflowError, match="already confirmed"):
        shipments.update_contract(clerk, sid, unit_price="410")
    with pytest.raises(WorkflowError):
        workflow.submit_step(clerk, sid, "contract", DD)


def test_steps_must_be_confirmed_in_order(sid):
    clerk = login("Clerk")
    workflow.submit_step(clerk, sid, "invoice", DD)
    with pytest.raises(WorkflowError, match="'contract' documents first"):
        workflow.confirm_step(login("Manager"), sid, "invoice", DD)
    assert series_value("INV") == 12


def test_status_machine_allows_only_defined_transitions():
    d = Document(status="Draft")
    workflow.set_status(d, "Checked")
    workflow.set_status(d, "Confirmed")
    with pytest.raises(WorkflowError):
        workflow.set_status(d, "Draft")                 # a confirmed document never goes back
    workflow.set_status(d, "Superseded")
    with pytest.raises(WorkflowError):
        workflow.set_status(d, "Confirmed")
    with pytest.raises(WorkflowError):
        workflow.set_status(Document(status="Draft"), "Confirmed")   # must be checked first


# ---- Layer 1 blocks, atomicity, staleness ------------------------------------------------------------

def test_failed_checks_block_submit_and_confirm(sid):
    with session_scope() as s:
        s.scalar(select(Party)).iec = ""                           # the buyer's IEC went missing
    clerk = login("Clerk")
    with pytest.raises(ChecksFailed) as exc:
        workflow.submit_step(clerk, sid, "contract", DD)
    failed = {r.rule for r in exc.value.results if not r.ok}
    assert "required_fields" in failed and "IEC" in str(exc.value)
    assert {d.status for d in documents.list_documents(clerk, sid)} == {"Draft"}
    with pytest.raises(WorkflowError):
        workflow.confirm_step(login("Manager"), sid, "contract", DD)
    assert series_value("SC") == 112


def test_failure_during_confirm_rolls_back_so_no_number_is_lost(sid, monkeypatch):
    workflow.submit_step(login("Clerk"), sid, "contract", DD)
    real = render.render_docx
    calls = {"n": 0}

    def flaky(doc_type, snap, **kw):
        calls["n"] += 1
        if doc_type == "PI":
            raise RuntimeError("renderer crashed")
        return real(doc_type, snap, **kw)

    monkeypatch.setattr(render, "render_docx", flaky)
    with pytest.raises(RuntimeError):
        workflow.confirm_step(login("Manager"), sid, "contract", DD)
    assert count(NumberIssue) == 0 and series_value("SC") == 112
    assert {d.status for d in documents.list_documents(login("Clerk"), sid)} == {"Checked"}
    monkeypatch.setattr(render, "render_docx", real)
    res = workflow.confirm_step(login("Manager"), sid, "contract", DD)
    assert res.numbers["sc_number"] == "SC2026-113"                 # the very same number: no gap


def test_data_changed_after_submit_must_be_resubmitted(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    workflow.submit_step(clerk, sid, "contract", DD)
    shipments.update_contract(clerk, sid, unit_price="410")          # price changed after submitting
    with pytest.raises(WorkflowError, match="changed since it was submitted"):
        workflow.confirm_step(mgr, sid, "contract", DD)
    workflow.submit_step(clerk, sid, "contract", DD)
    workflow.confirm_step(mgr, sid, "contract", DD)
    sc = documents.get_file(mgr, docs_of(mgr, sid)["SC"].id, "docx")[1]
    assert "USD 410.00 M/tons" in render.docx_text(sc) and "USD 22,140.00" in render.docx_text(sc)


def test_check_step_reports_every_rule_without_changing_anything(sid):
    rep = workflow.check_step(login("Clerk"), sid, "contract", DD)
    assert rep.ok and {r.rule for r in rep.results} == workflow.rules_for("contract")
    assert count(Document) == 0


def test_later_steps_recheck_earlier_rules():
    assert workflow.rules_for("contract") < workflow.rules_for("invoice") < workflow.rules_for("loading") \
        < workflow.rules_for("forms")


# ---- shipments: validation, calculations, visibility ------------------------------------------------------

def _buyer_commodity():
    with session_scope() as s:
        return s.scalar(select(Party.id)), s.scalar(select(Commodity.id))


def test_create_shipment_calculates_contract_value_and_advance(db_url):
    mgr = login("Manager")
    b, c = _buyer_commodity()
    new = shipments.create_shipment(mgr, buyer_id=b, commodity_id=c, quantity_kg="54000", unit_price="730",
                                    tolerance_pct="10", advance_pct="50", sc_date=date(2026, 12, 8))
    v = shipments.get_view(mgr, new)
    assert v.contract_value == Decimal("39420.00") and v.advance_amount == Decimal("19710.00")
    assert v.status == "Draft" and v.currency == "USD" and v.reference.startswith("EVERSHINE METALS")
    v2 = shipments.update_contract(mgr, new, unit_price="400", advance_pct="100")
    assert v2.contract_value == Decimal("21600.00") and v2.advance_amount == Decimal("21600.00")


def test_create_shipment_validation(db_url):
    mgr, b, c = login("Manager"), *_buyer_commodity()
    ok = dict(buyer_id=b, commodity_id=c, quantity_kg="1000", unit_price="1", sc_date=date(2026, 1, 1))
    with pytest.raises(ValidationError):
        shipments.create_shipment(mgr, **{**ok, "unit_price": 400.5})          # float money rejected
    with pytest.raises(ValidationError):
        shipments.create_shipment(mgr, **{**ok, "quantity_kg": "-5"})
    with pytest.raises(ValidationError):
        shipments.create_shipment(mgr, **{**ok, "quantity_kg": "abc"})
    with pytest.raises(ValidationError):
        shipments.create_shipment(mgr, **{**ok, "buyer_id": 999})
    with pytest.raises(ValidationError):
        shipments.create_shipment(mgr, **{**ok, "tolerance_pct": "150"})
    with pytest.raises(ValidationError):
        shipments.create_shipment(mgr, **{**ok, "packing": "Crates"})
    with pytest.raises(ValidationError, match="Missing"):
        shipments.create_shipment(mgr, buyer_id=b)
    with pytest.raises(ValidationError, match="Unknown"):
        shipments.create_shipment(mgr, **ok, hack="x")


def test_only_starters_can_create_shipments(db_url):
    b, c = _buyer_commodity()
    ok = dict(buyer_id=b, commodity_id=c, quantity_kg="1000", unit_price="1", sc_date=date(2026, 1, 1))
    assert shipments.create_shipment(login("Clerk"), **ok)
    with pytest.raises(PermissionDenied):
        shipments.create_shipment(login("Owner"), **ok)


def test_clerk_sees_only_own_shipments_manager_sees_all(db_url):
    clerk, mgr, b_c = login("Clerk"), login("Manager"), _buyer_commodity()
    ok = dict(buyer_id=b_c[0], commodity_id=b_c[1], quantity_kg="1000", unit_price="1", sc_date=date(2026, 1, 1))
    mine = shipments.create_shipment(mgr, **ok)                       # created by the manager
    assert [v.id for v in shipments.list_views(clerk)] == [shipment_id()]  # the seeded one is the clerk's own
    assert {v.id for v in shipments.list_views(mgr)} == {shipment_id(), mine}
    with pytest.raises(PermissionDenied):
        shipments.get_view(clerk, mine)
    with pytest.raises(PermissionDenied):
        documents.generate_step(clerk, mine, "contract", DD)


def test_other_tenants_cannot_reach_this_shipment(sid):
    with session_scope() as s:
        t2 = Tenant(name="Other Exporter")
        s.add(t2)
        s.flush()
        u = AppUser(tenant_id=t2.id, email="m@other.example", full_name="M", role="Manager",
                    password_hash=auth.hash_password("x"))
        s.add(u)
        s.flush()
        other = auth.CurrentUser(u.id, t2.id, u.email, u.full_name, "Manager")
    with pytest.raises(LookupError):
        shipments.get_view(other, sid)
    with pytest.raises(LookupError):
        documents.generate_step(other, sid, "contract", DD)
    with pytest.raises(LookupError):
        workflow.confirm_step(other, sid, "contract", DD)
    assert shipments.list_views(other) == []


def test_files_are_tenant_scoped(sid):
    clerk = login("Clerk")
    out = documents.generate_step(clerk, sid, "contract", DD)
    from services import storage
    with session_scope() as s:
        fid = s.scalar(select(Document.file_id).where(Document.id == out[0].id))
        with pytest.raises(FileNotFoundError):
            storage.read(s, 999, fid)                                # wrong tenant id
        assert storage.read(s, clerk.tenant_id, fid)[:2] == b"PK"   # a .docx is a zip
