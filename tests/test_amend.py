"""Stage 8: amendments (Rev N), listing affected documents, Void."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.models import Document, NumberIssue
from helpers import login, shipment_id
from services import documents, fields, shipments, workflow
from services.auth import PermissionDenied
from services.db import session_scope
from services.errors import WorkflowError

DD = date(2026, 10, 19)


@pytest.fixture()
def sid(db_url):
    return shipment_id()


def _confirm(sid, *steps):
    clerk, mgr = login("Clerk"), login("Manager")
    for step in steps:
        documents.generate_step(clerk, sid, step, DD)
        workflow.submit_step(clerk, sid, step)
        workflow.confirm_step(mgr, sid, step)


def _issues():
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(NumberIssue))


def test_field_dictionary_lists_the_documents_a_change_touches():
    assert set(fields.documents_using("unit_price")) >= {"SC", "PI", "INV"}
    assert "PL" not in fields.documents_using("unit_price")


def test_impact_lists_confirmed_documents_from_the_step_onwards(sid):
    _confirm(sid, "contract", "invoice")
    got = {(d.doc_type) for d in workflow.amendment_impact(login("Clerk"), sid, "contract")}
    assert got == {"SC", "PI", "INV", "PL"}
    assert {d.doc_type for d in workflow.amendment_impact(login("Clerk"), sid, "invoice")} == {"INV", "PL"}


def test_amendment_keeps_the_number_creates_rev1_and_supersedes_on_confirm(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm(sid, "contract")
    before = _issues()
    new = workflow.amend(clerk, sid, "contract", "Buyer asked for USD 410 per MT")
    assert sorted(d.doc_type for d in new) == ["PI", "SC"] and all(d.revision == 1 for d in new)
    assert all(d.label == f"{'SC' if d.doc_type == 'SC' else 'PI'}2026-113 Rev 1" for d in new)
    shipments.update_contract(clerk, sid, unit_price="410")                    # unlocked by the amendment
    workflow.submit_step(clerk, sid, "contract")
    res = workflow.confirm_step(mgr, sid, "contract")
    assert _issues() == before                                                 # no new number consumed
    docs = documents.list_documents(mgr, sid)
    by = {(d.doc_type, d.revision): d.status for d in docs}
    assert by[("SC", 0)] == "Superseded" and by[("SC", 1)] == "Confirmed"
    assert by[("PI", 0)] == "Superseded" and by[("PI", 1)] == "Confirmed"
    new_sc = next(d for d in docs if d.doc_type == "SC" and d.revision == 1)
    assert new_sc.number == "SC2026-113"
    name, data, _ = documents.get_file(mgr, new_sc.id, "pdf")
    assert "Rev1" in name
    assert shipments.get_view(mgr, sid).unit_price == Decimal("410")


def test_the_confirmed_original_is_untouched_by_the_amendment(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm(sid, "contract")
    old = next(d for d in documents.list_documents(mgr, sid) if d.doc_type == "SC")
    _, pdf_before, _ = documents.get_file(mgr, old.id, "pdf")
    workflow.amend(clerk, sid, "contract", "price correction")
    shipments.update_contract(clerk, sid, unit_price="999")
    documents.generate_step(clerk, sid, "contract", DD)
    _, pdf_after, _ = documents.get_file(mgr, old.id, "pdf")
    assert pdf_before == pdf_after
    with session_scope() as s:
        assert s.scalar(select(Document.field_snapshot).where(Document.id == old.id))["unit_price"] != "999.00"


def test_amending_the_contract_reopens_later_steps_and_blocks_their_confirm(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm(sid, "contract", "invoice")
    new = workflow.amend(clerk, sid, "contract", "price correction")
    assert {d.doc_type for d in new} == {"SC", "PI", "INV", "PL"}
    docs = documents.list_documents(mgr, sid)
    assert {(d.doc_type, d.revision, d.status) for d in docs if d.revision == 1} == \
        {("SC", 1, "Draft"), ("PI", 1, "Draft"), ("INV", 1, "Draft"), ("PL", 1, "Draft")}
    with pytest.raises(WorkflowError):
        workflow.confirm_step(mgr, sid, "invoice")                             # contract must be confirmed first


def test_amend_requires_a_reason_a_permission_and_something_confirmed(sid):
    clerk = login("Clerk")
    with pytest.raises(WorkflowError, match="nothing confirmed"):
        workflow.amend(clerk, sid, "contract", "no docs yet")
    _confirm(sid, "contract")
    with pytest.raises(WorkflowError, match="reason"):
        workflow.amend(clerk, sid, "contract", "  ")
    with pytest.raises(PermissionDenied):
        workflow.amend(login("Owner"), sid, "contract", "owner cannot request corrections")


def test_void_retires_the_whole_step_and_the_number_is_not_reused(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm(sid, "contract", "invoice")
    docs = documents.list_documents(mgr, sid)
    inv = next(d for d in docs if d.doc_type == "INV")
    with pytest.raises(WorkflowError, match="Void the confirmed"):
        workflow.void_document(mgr, sid, next(d.id for d in docs if d.doc_type == "SC"), "wrong buyer")
    voided = workflow.void_document(mgr, sid, inv.id, "issued to the wrong buyer")
    assert {d.doc_type for d in voided} == {"INV", "PL"} and {d.status for d in voided} == {"Void"}
    with pytest.raises(WorkflowError):
        workflow.void_document(mgr, sid, inv.id, "again")
    assert [x for x in workflow.step_statuses(mgr, sid) if x.step == "invoice"][0].state == "empty"
    # re-issue: the retired number is not handed out again
    _confirm_again = documents.generate_step(clerk, sid, "invoice", DD)
    workflow.submit_step(clerk, sid, "invoice")
    workflow.confirm_step(mgr, sid, "invoice")
    nums = {d.number for d in documents.list_documents(mgr, sid) if d.doc_type == "INV"}
    assert inv.number in nums and len(nums) == 2


def test_only_confirm_permission_can_void(sid):
    _confirm(sid, "contract")
    sc = next(d for d in documents.list_documents(login("Manager"), sid) if d.doc_type == "SC")
    with pytest.raises(PermissionDenied):
        workflow.void_document(login("Clerk"), sid, sc.id, "clerk should not")
