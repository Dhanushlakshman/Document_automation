"""Stage 6: Customs Letter + CTR per container, package rows, PSIC draft."""
from datetime import date
from decimal import Decimal

import pytest

from helpers import CTR_SAMPLE_ROWS, login, shipment_id
from services import documents, shipments, workflow
from services.errors import ChecksFailed, ValidationError, WorkflowError
from services.db import session_scope
from db.models import Shipment
from sqlalchemy import select

DD = date(2026, 10, 19)


@pytest.fixture()
def sid(db_url):
    return shipment_id()


def _bags_mode(sid):
    with session_scope() as s:
        s.scalar(select(Shipment).where(Shipment.id == sid)).packing = "Bags"


def _to_loading(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    for step in ("contract", "invoice"):
        documents.generate_step(clerk, sid, step, DD)
        workflow.submit_step(clerk, sid, step)
        workflow.confirm_step(mgr, sid, step)


def test_loose_cargo_gets_one_customs_letter_per_container_and_no_ctr(sid):
    _to_loading(sid)
    out = documents.generate_step(login("Clerk"), sid, "loading", DD)
    kinds = sorted((d.doc_type, d.sub_key) for d in out)
    assert kinds == [("CL", "BMOU2252750"), ("CL", "KIAU5083438"), ("PSIC", "")]


def test_parse_bag_text():
    assert shipments.parse_bag_text("1046 2\n514,2\n\n994\t4") == [("1046", "2"), ("514", "2"), ("994", "4")]
    with pytest.raises(ValidationError, match="Line 2"):
        shipments.parse_bag_text("1 2\n3")


def test_save_bags_computes_net_and_validates(sid):
    clerk = login("Clerk")
    c = shipments.get_view(clerk, sid).containers[0]
    shipments.save_bags(clerk, sid, c.id, CTR_SAMPLE_ROWS)
    rows = shipments.get_bags(clerk, sid, c.id)
    assert len(rows) == 17 and rows[0]["net_kg"] == Decimal("1044") and rows[0]["sn"] == 1
    assert sum(r["net_kg"] for r in rows) == sum(Decimal(g - t) for g, t in CTR_SAMPLE_ROWS)
    with pytest.raises(ValidationError, match="tare"):
        shipments.save_bags(clerk, sid, c.id, [("10", "10")])
    with pytest.raises(ValidationError):
        shipments.save_bags(clerk, sid, c.id, [(10.5, "1")])
    assert len(shipments.get_bags(clerk, sid, c.id)) == 17            # failed saves changed nothing


def test_one_ctr_per_container_and_totals_match(sid):
    _bags_mode(sid)
    clerk = login("Clerk")
    _to_loading(sid)
    for c in shipments.get_view(clerk, sid).containers:
        # split the container's net exactly across 4 packages with tare 2 each
        net = c.net_kg
        base = (net / 4).quantize(Decimal("1"))
        nets = [base, base, base, net - 3 * base]
        shipments.save_bags(clerk, sid, c.id, [(n + 2, 2) for n in nets])
    out = documents.generate_step(clerk, sid, "loading", DD)
    assert sorted((d.doc_type, d.sub_key) for d in out if d.doc_type == "CTR") == \
        [("CTR", "BMOU2252750"), ("CTR", "KIAU5083438")]
    workflow.submit_step(clerk, sid, "loading")             # ctr_arithmetic passes


def test_ctr_total_that_differs_from_container_net_is_blocked(sid):
    _bags_mode(sid)
    clerk = login("Clerk")
    _to_loading(sid)
    for c in shipments.get_view(clerk, sid).containers:
        shipments.save_bags(clerk, sid, c.id, [(c.net_kg + 2 - 1, 2)])   # 1 kg short
    documents.generate_step(clerk, sid, "loading", DD)
    with pytest.raises(ChecksFailed) as e:
        workflow.submit_step(clerk, sid, "loading")
    assert any(r.rule == "ctr_arithmetic" and not r.ok for r in e.value.results)


def test_loading_confirm_locks_bags(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _to_loading(sid)
    documents.generate_step(clerk, sid, "loading", DD)
    workflow.submit_step(clerk, sid, "loading")
    workflow.confirm_step(mgr, sid, "loading")
    c = shipments.get_view(clerk, sid).containers[0]
    with pytest.raises(WorkflowError):
        shipments.save_bags(clerk, sid, c.id, [("10", "1")])
