"""Stage 9: advisory review. Notes are non-blocking and a person accepts or dismisses them."""
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from db.models import Shipment
from helpers import login, shipment_id
from services import ai_review, documents, shipments, workflow
from services.ai_review import ReviewInput, RuleBasedReviewer
from services.auth import PermissionDenied
from services.db import session_scope
from services.errors import ValidationError

SAMPLE = Path(__file__).resolve().parent.parent / "samples/First_Recycling_Templates/03_Booking_Confirmation_2x20_SIN-KAT.pdf"
DD = date(2026, 10, 19)


@pytest.fixture()
def sid(db_url):
    return shipment_id()


def codes(notes):
    return {n.code for n in notes}


def view(sid):
    return shipments.get_view(login("Manager"), sid)


def with_(v, **kw):
    from dataclasses import replace
    return replace(v, **kw)


# ---- the reviewer on its own (pure) -------------------------------------------------------------

def test_demo_shipment_only_triggers_the_real_weight_advisory(sid):
    """The client's own sample has 26,300 kg net in a 20' box against a 26 t limit: worth a human look."""
    r = RuleBasedReviewer()
    d = ReviewInput(view(sid), "72044900")
    assert r.review(d, "contract") == [] and r.review(d, "loading")[0].code == "weight_limit"
    n = r.review(d, "invoice")
    assert [x.code for x in n] == ["weight_limit"] and "BMOU2252750" in n[0].message and "26,300" in n[0].message


def test_payment_amount_that_matches_neither_value_nor_advance_is_flagged(sid):
    # the sample contract states a different amount in its payment clause than the contract value
    v = with_(view(sid), payment_terms="Buyer shall pay 100% payment (Being USD 39,420.00) of the contract")
    n = RuleBasedReviewer().review(ReviewInput(v, "72044900"), "contract")
    assert codes(n) == {"payment_amount"} and "39,420.00" in n[0].message and "21,600.00" in n[0].message


def test_price_far_from_earlier_contracts_is_flagged(sid):
    v = view(sid)
    other = with_(v, id=99, unit_price=Decimal("400"))
    high = with_(v, unit_price=Decimal("730"))
    assert codes(RuleBasedReviewer().review(ReviewInput(high, "72044900", [other]), "contract")) == {"price_deviation"}
    ok = with_(v, unit_price=Decimal("420"))
    assert RuleBasedReviewer().review(ReviewInput(ok, "72044900", [other]), "contract") == []
    assert RuleBasedReviewer().review(ReviewInput(high, "72044900", []), "contract") == []   # nothing to compare


def test_hs_code_that_does_not_fit_the_described_metal_is_flagged(sid):
    n = RuleBasedReviewer().review(ReviewInput(view(sid), "76020000"), "contract")     # aluminium HS on steel scrap
    assert codes(n) == {"hs_description"}
    al = with_(view(sid), commodity="ALUMINIUM 6061 & 6063")
    assert RuleBasedReviewer().review(ReviewInput(al, "76020010"), "contract") == []


def test_container_over_the_booking_weight_limit_is_flagged(sid):
    v = view(sid)
    heavy = with_(v, weight_limit_kg=Decimal("26000"),
                  containers=(with_(v.containers[0], net_kg=Decimal("26500")), v.containers[1]))
    n = RuleBasedReviewer().review(ReviewInput(heavy, "72044900"), "invoice")
    assert codes(n) == {"weight_limit"} and "BMOU2252750" in n[0].message


def test_booking_dates_that_disagree_are_flagged(sid):
    v = with_(view(sid), booking_issue_date=date(2025, 12, 29), booking_date=date(2026, 12, 8),
              etd=date(2026, 12, 30))
    assert "booking_dates" in codes(RuleBasedReviewer().review(ReviewInput(v, "72044900"), "invoice"))


def test_booking_commodity_text_that_differs_from_the_contract_is_flagged(sid):
    d = ReviewInput(view(sid), "72044900", booking_commodity="MS STEEL SCRAPS")
    assert "booking_commodity" not in codes(RuleBasedReviewer().review(d, "invoice"))   # steel scrap = steel scrap
    d2 = ReviewInput(view(sid), "72044900", booking_commodity="SILICON SHEETS")
    assert "booking_commodity" in codes(RuleBasedReviewer().review(d2, "invoice"))


# ---- the service --------------------------------------------------------------------------------

def _drift(sid):
    clerk = login("Clerk")
    shipments.update_contract(clerk, sid, payment_terms="Buyer shall pay 100% payment (Being USD 39,420.00) now")


def test_notes_are_stored_deduplicated_and_never_block_submit(sid):
    clerk = login("Clerk")
    _drift(sid)
    documents.generate_step(clerk, sid, "contract", DD)
    docs = workflow.submit_step(clerk, sid, "contract")              # does not raise: notes are advisory
    assert {d.status for d in docs} == {"Checked"}
    notes = ai_review.list_notes(clerk, sid)
    assert len(notes) == 1 and notes[0].status == "open" and "payment_amount" in notes[0].message
    ai_review.review_step(clerk, sid, "contract")
    assert len(ai_review.list_notes(clerk, sid)) == 1                # same finding is not stored twice


def test_accept_and_dismiss_change_only_the_note(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _drift(sid)
    documents.generate_step(clerk, sid, "contract", DD)
    workflow.submit_step(clerk, sid, "contract")
    n = ai_review.list_notes(clerk, sid)[0]
    assert ai_review.resolve_note(mgr, n.id, "dismissed").status == "dismissed"
    assert ai_review.list_notes(mgr, sid, include_resolved=False) == []
    with pytest.raises(ValidationError):
        ai_review.resolve_note(mgr, n.id, "maybe")
    with pytest.raises(PermissionDenied):
        ai_review.resolve_note(_no_rights(), n.id, "accepted")
    # the dismissed note did not unblock or alter anything: the documents are still Checked
    assert {d.status for d in documents.list_documents(mgr, sid) if d.doc_type == "SC"} == {"Checked"}
    workflow.confirm_step(mgr, sid, "contract")                       # advisory notes never block Confirm either


def _no_rights():
    from services.auth import CurrentUser
    return CurrentUser(999, 1, "x@y", "Nobody", "Clerk", frozenset({"fetch_own"}))


def test_booking_sample_through_the_reviewer_raises_the_three_known_problems(sid):
    """The real SS Navigation booking differs from our contract: cargo text and dates."""
    clerk = login("Clerk")
    p = shipments.propose_booking(clerk, sid, SAMPLE.name, SAMPLE.read_bytes())
    shipments.apply_booking(clerk, sid, p["fields"], p["file_id"])
    v = shipments.get_view(clerk, sid)
    assert v.booking_issue_date == date(2025, 12, 29) and v.booking_date == date(2026, 12, 8)
    with session_scope() as s:
        sh = s.scalar(select(Shipment).where(Shipment.id == sid))
        inp = ai_review._input(s, login("Manager"), sh)
    assert inp.booking_commodity == "MS STEEL SCRAPS"
    got = codes(RuleBasedReviewer().review(inp, "invoice"))
    assert "booking_dates" in got and "booking_commodity" not in got     # steel scrap vs MS steel scraps agree
