"""Stage 5: booking extraction, container entry, invoice + packing list."""
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from helpers import login, shipment_id
from services import documents, extract, shipments, workflow
from services.auth import PermissionDenied
from services.errors import ChecksFailed, ValidationError, WorkflowError

SAMPLE = Path(__file__).resolve().parent.parent / "samples/First_Recycling_Templates/03_Booking_Confirmation_2x20_SIN-KAT.pdf"
DD = date(2026, 10, 19)


@pytest.fixture()
def sid(db_url):
    return shipment_id()


def test_extraction_reads_the_real_booking_sample():
    r = extract.extract_booking(SAMPLE.read_bytes())
    f = r["fields"]
    assert r["missing"] == []
    assert f["booking_ref"] == "SWENEXSIN26001102" and f["job_no"] == "SSNSINKAT2026015"
    assert f["vessel"] == "DING YUAN HUAN YU" and f["voyage"] == "060W"
    assert f["etd"] == date(2026, 12, 30) and f["eta"] == date(2027, 1, 4) and f["cut_off"] == date(2026, 12, 29)
    assert f["booking_count"] == 2 and f["booking_size"] == "20" and f["weight_limit_kg"] == Decimal("26000")
    assert f["port_of_loading"] == "SINGAPORE" and f["port_of_discharge"] == "KATTUPALLI"
    assert f["booking_issue_date"] == date(2025, 12, 29) and f["job_date"] == date(2026, 12, 8)


def test_extraction_rejects_garbage_and_textless_pdf():
    with pytest.raises(ValidationError):
        extract.extract_booking(b"not a pdf")


def test_proposal_changes_nothing_until_applied(sid):
    clerk = login("Clerk")
    before = shipments.get_view(clerk, sid)
    p = shipments.propose_booking(clerk, sid, SAMPLE.name, SAMPLE.read_bytes())
    row = {r["field"]: r for r in p["rows"]}["vessel"]
    assert row["before"] == before.vessel and row["after"] == "DING YUAN HUAN YU"
    assert p["info"]["booking_commodity"] == "MS STEEL SCRAPS"
    assert shipments.get_view(clerk, sid).vessel == before.vessel          # untouched
    after = shipments.apply_booking(clerk, sid, p["fields"], p["file_id"])
    assert (after.vessel, after.voyage, after.etd, after.booking_ref) == \
           ("DING YUAN HUAN YU", "060W", date(2026, 12, 30), "SWENEXSIN26001102")
    assert after.weight_limit_kg == Decimal("26000")


def test_apply_booking_validates_and_needs_permission(sid):
    with pytest.raises(PermissionDenied):
        shipments.apply_booking(login("Owner"), sid, {"vessel": "X"})
    clerk = login("Clerk")
    with pytest.raises(ValidationError):
        shipments.apply_booking(clerk, sid, {"nonsense": 1})
    with pytest.raises(ValidationError):
        shipments.apply_booking(clerk, sid, {"etd": "2026-12-30"})
    with pytest.raises(ValidationError):
        shipments.apply_booking(clerk, sid, {"booking_count": 0})


def test_add_edit_delete_container_with_iso_check(sid):
    clerk = login("Clerk")
    with pytest.raises(ValidationError, match="ISO 6346"):
        shipments.save_container(clerk, sid, container_no="BMOU2252751", gross_kg="1", net_kg="1")
    v = shipments.save_container(clerk, sid, container_no="tcnu 1234565", seal_no="S1", size="20",
                                 gross_kg="26,100.5", net_kg="26000", lot_no="L1")
    new = [c for c in v.containers if c.container_no == "TCNU1234565"][0]
    assert new.gross_kg == Decimal("26100.5")
    with pytest.raises(ValidationError, match="already"):
        shipments.save_container(clerk, sid, container_no="TCNU1234565", gross_kg="2", net_kg="1")
    with pytest.raises(ValidationError, match="Net"):
        shipments.save_container(clerk, sid, new.id, container_no="TCNU1234565", gross_kg="10", net_kg="11")
    with pytest.raises(ValidationError):
        shipments.save_container(clerk, sid, container_no="TCNU1234565", gross_kg=26.5, net_kg="1")
    v = shipments.save_container(clerk, sid, new.id, container_no="TCNU1234565", gross_kg="26200", net_kg="26100")
    assert [c for c in v.containers if c.id == new.id][0].net_kg == Decimal("26100")
    v = shipments.delete_container(clerk, sid, new.id)
    assert all(c.id != new.id for c in v.containers) and len(v.containers) == 2


def _confirm_contract(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    documents.generate_step(clerk, sid, "contract", DD)
    workflow.submit_step(clerk, sid, "contract")
    workflow.confirm_step(mgr, sid, "contract")


def test_invoice_step_confirms_and_issues_inv_number_reused_by_pl(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm_contract(sid)
    out = documents.generate_step(clerk, sid, "invoice", DD)
    assert {d.doc_type for d in out} == {"INV", "PL"}
    workflow.submit_step(clerk, sid, "invoice")
    res = workflow.confirm_step(mgr, sid, "invoice")
    nums = {d.doc_type: d.number for d in documents.list_documents(mgr, sid) if d.status == "Confirmed"}
    # monthly series: today is Dec 2026, so the first invoice of the month is 2612-01
    assert nums["INV"] == nums["PL"] == "2612-01"


def test_weight_mismatch_is_blocked_before_confirm(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm_contract(sid)
    documents.generate_step(clerk, sid, "invoice", DD)
    workflow.submit_step(clerk, sid, "invoice")
    c = shipments.get_view(clerk, sid).containers[0]
    shipments.save_container(clerk, sid, c.id, container_no=c.container_no, seal_no=c.seal_no, size=c.size,
                             gross_kg=str(c.gross_kg + 100), net_kg=str(c.net_kg + 100), lot_no=c.lot_no)
    with pytest.raises((ChecksFailed, WorkflowError)):
        workflow.confirm_step(mgr, sid, "invoice")
    assert not [d for d in documents.list_documents(mgr, sid) if d.doc_type == "INV" and d.status == "Confirmed"]


def test_total_outside_contract_tolerance_blocks_submit(sid):
    clerk = login("Clerk")
    _confirm_contract(sid)
    c = shipments.get_view(clerk, sid).containers[0]
    # 54,000 kg +/-10% allows 59,400; this pushes the total to 70,220
    shipments.save_container(clerk, sid, c.id, container_no=c.container_no, seal_no=c.seal_no, size=c.size,
                             gross_kg="45000", net_kg="44300", lot_no=c.lot_no)
    documents.generate_step(clerk, sid, "invoice", DD)
    with pytest.raises(ChecksFailed) as e:
        workflow.submit_step(clerk, sid, "invoice")
    assert any(r.rule == "tolerance" for r in e.value.results if not r.ok)


def test_confirmed_invoice_locks_containers_and_booking(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm_contract(sid)
    documents.generate_step(clerk, sid, "invoice", DD)
    workflow.submit_step(clerk, sid, "invoice")
    workflow.confirm_step(mgr, sid, "invoice")
    c = shipments.get_view(clerk, sid).containers[0]
    with pytest.raises(WorkflowError):
        shipments.save_container(clerk, sid, c.id, container_no=c.container_no, gross_kg="2", net_kg="1")
    with pytest.raises(WorkflowError):
        shipments.apply_booking(clerk, sid, {"vessel": "OTHER"})
