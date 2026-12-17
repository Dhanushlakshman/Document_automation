"""Stage 7: the B/L gate and Forms 6 / 9 / COO."""
from datetime import date

import pytest

from helpers import login, shipment_id, norm_text
from services import documents, shipments, workflow, render
from services.auth import PermissionDenied
from services.errors import ChecksFailed, ValidationError, WorkflowError

DD = date(2026, 10, 19)


@pytest.fixture()
def sid(db_url):
    return shipment_id()


def _through_loading(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    for step in ("contract", "invoice", "loading"):
        documents.generate_step(clerk, sid, step, DD)
        workflow.submit_step(clerk, sid, step)
        workflow.confirm_step(mgr, sid, step)


def test_forms_are_blocked_until_the_bl_number_is_entered(sid):
    clerk = login("Clerk")
    _through_loading(sid)
    with pytest.raises(WorkflowError, match="Bill of Lading"):
        documents.generate_step(clerk, sid, "forms", DD)
    with pytest.raises(WorkflowError):                 # nothing to submit either
        workflow.submit_step(clerk, sid, "forms")


def test_bl_number_validation_and_permission(sid):
    with pytest.raises(ValidationError):
        shipments.set_bl_number(login("Clerk"), sid, "x")
    with pytest.raises(PermissionDenied):
        shipments.set_bl_number(login("Owner"), sid, "SWNSINKAT26005296")
    v = shipments.set_bl_number(login("Clerk"), sid, " swnsinkat26005296 ")
    assert v.bl_number == "SWNSINKAT26005296"


def test_forms_confirm_with_bl_and_reuse_the_invoice_number(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _through_loading(sid)
    shipments.set_bl_number(clerk, sid, "SWNSINKAT26005296")
    out = documents.generate_step(clerk, sid, "forms", DD)
    assert {d.doc_type for d in out} == {"F6", "F9", "COO"}
    workflow.submit_step(clerk, sid, "forms")
    workflow.confirm_step(mgr, sid, "forms")
    docs = [d for d in documents.list_documents(mgr, sid) if d.status == "Confirmed"]
    nums = {d.doc_type: d.number for d in docs}
    assert nums["F6"] == nums["F9"] == nums["COO"] == nums["INV"] == nums["PL"]
    assert len(docs) == 10        # SC PI INV PL PSIC 2xCL F6 F9 COO


def test_bl_number_appears_in_the_rendered_forms(sid):
    clerk = login("Clerk")
    _through_loading(sid)
    shipments.set_bl_number(clerk, sid, "SWNSINKAT26005296")
    documents.generate_step(clerk, sid, "forms", DD)
    for d in documents.list_documents(clerk, sid):
        if d.doc_type in ("F6", "F9", "COO"):
            _, data, _ = documents.get_file(clerk, d.id, "docx")
            assert "SWNSINKAT26005296" in norm_text(render.docx_text(data)).replace(" ", "")


def test_bl_locked_after_forms_confirmed(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _through_loading(sid)
    shipments.set_bl_number(clerk, sid, "SWNSINKAT26005296")
    documents.generate_step(clerk, sid, "forms", DD)
    workflow.submit_step(clerk, sid, "forms")
    workflow.confirm_step(mgr, sid, "forms")
    with pytest.raises(WorkflowError):
        shipments.set_bl_number(clerk, sid, "OTHERBL12345")
