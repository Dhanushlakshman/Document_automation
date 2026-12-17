"""The assistant carries on after the Sales Contract: booking PDF, containers, Commercial Invoice + Packing List."""
from pathlib import Path

import pytest

from helpers import SAMPLES, login
from services import assistant, documents, llm, shipments, workflow

ANSWERS = ["evershine", "rerollable steel scrap", "54", "400", "10", "EX-YARD", "100", "loose", "20", "12.10.2026"]
BOOKING = SAMPLES / "03_Booking_Confirmation_2x20_SIN-KAT.pdf"
BOX1 = "BMOU2252750, SWEN 09052, 26300, 26300"
BOX2 = "KIAU5083438, SWEN 09053, 25920, 25920"


@pytest.fixture(autouse=True)
def _db(db_url, monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: None)


def talk(state, *messages, role="Manager"):
    reply = ""
    for m in messages:
        reply = assistant.handle(login(role), state, m)
    return reply


def saved_chat(confirm_contract=True):
    s = assistant.new_state()
    talk(s, *ANSWERS, "skip", "save")
    mgr = login("Manager")
    if confirm_contract:
        documents.generate_step(mgr, s["shipment_id"], "contract")
        workflow.submit_step(mgr, s["shipment_id"], "contract")
        workflow.confirm_step(mgr, s["shipment_id"], "contract")
    assistant.refresh(mgr, s)
    return s


def upload(s):
    return assistant.read_booking(login("Manager"), s, BOOKING.name, BOOKING.read_bytes())


def test_before_the_contract_is_confirmed_the_chat_says_what_to_do_first():
    s = saved_chat(confirm_contract=False)
    assert assistant.stage(s) == "saved" and "confirm the Sales Contract" in assistant.question(s)
    assert not assistant.wants_pdf(s) and assistant.draft_button(s) == "Make draft Contract and Proforma"
    assert "do not need" in upload(s)


def test_after_the_contract_the_chat_asks_for_the_booking_pdf_and_saves_nothing_until_apply():
    s = saved_chat()
    assert assistant.stage(s) == "booking" and "upload the booking confirmation PDF" in assistant.question(s)
    assert assistant.wants_pdf(s) and assistant.draft_button(s) is None
    reply = upload(s)
    assert "DING YUAN HUAN YU" in reply and "Containers booked" in reply
    assert shipments.get_view(login("Manager"), s["shipment_id"]).vessel == ""        # only shown, not saved
    assert assistant.suggestions(login("Manager"), s) == ["apply"]
    talk(s, "apply")
    v = shipments.get_view(login("Manager"), s["shipment_id"])
    assert v.vessel == "DING YUAN HUAN YU" and v.booking_count == 2 and s["booking"] is None
    assert assistant.stage(s) == "loading" and "0 of 2 containers" in assistant.question(s)


def test_containers_one_by_one_then_drafts_of_invoice_and_packing_list():
    s = saved_chat()
    upload(s)
    talk(s, "apply")
    assert "Added BMOU2252750" in talk(s, BOX1) and "1 of 2" in assistant.question(s)
    assert "already in the list" in talk(s, BOX1)
    assert "not a valid container" in talk(s, "BMOU2252751, S1, 100, 100")
    talk(s, BOX2)
    assert assistant.stage(s) == "ready" and "OK." in assistant.question(s)
    assert assistant.draft_button(s) == "Make Commercial Invoice and Packing List"
    assert "Draft Commercial Invoice and Packing List are ready" in talk(s, "make drafts")
    mgr = login("Manager")
    assert {d.doc_type for d in documents.list_documents(mgr, s["shipment_id"])} == {"SC", "PI", "INV", "PL"}
    assert assistant.suggestions(mgr, s) == []                          # drafts exist: now submit on Documents
    workflow.submit_step(mgr, s["shipment_id"], "invoice")
    workflow.confirm_step(mgr, s["shipment_id"], "invoice")
    assistant.refresh(mgr, s)
    assert assistant.stage(s) == "done"


def test_change_your_mind_remove_a_container_or_skip_the_pdf_or_stop_early():
    s = saved_chat()
    talk(s, "skip")
    assert assistant.stage(s) == "loading" and "0 containers added" in assistant.question(s)
    assert "at least one container" in talk(s, "done")
    talk(s, BOX1)
    assert "Removed BMOU2252750" in talk(s, "remove container 1")
    assert "no container 3" in talk(s, "remove container 3")
    talk(s, BOX1, BOX2, "done")
    assert assistant.stage(s) == "ready"
    talk(s, "remove container 2")
    assert assistant.stage(s) == "loading"


def test_weight_outside_the_contract_range_is_explained_and_a_bad_pdf_is_refused():
    s = saved_chat()
    upload(s)
    talk(s, "apply")
    talk(s, BOX1)
    assert "above the booking limit" in talk(s, "KIAU5083438, SWEN 09053, 30000, 100")
    assert "OUTSIDE" in assistant.question(s)
    s2 = saved_chat()
    assert "Could not read the PDF" in assistant.read_booking(login("Manager"), s2, "x.pdf", b"not a pdf")
    assert s2["booking"] is None and assistant.stage(s2) == "booking"


def test_the_owner_cannot_use_the_chat_to_change_anything():
    s = saved_chat()
    assert "lacks permission" in assistant.read_booking(login("Owner"), s, BOOKING.name, BOOKING.read_bytes())
