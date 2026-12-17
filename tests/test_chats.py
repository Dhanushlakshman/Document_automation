"""Saved chats: reopen later, change something, and never overwrite newer data."""
import pytest

from helpers import login
from services import assistant, chats, llm, shipments

ANSWERS = ["evershine", "rerollable steel scrap", "54", "400", "10", "EX-YARD", "100", "loose", "20", "12.10.2026"]


@pytest.fixture(autouse=True)
def _db(db_url, monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: None)


def talk(state, *messages):
    reply = ""
    for m in messages:
        reply = assistant.handle(login("Manager"), state, m)
    return reply


def test_a_chat_is_saved_listed_and_reopened_only_by_its_owner():
    mgr, s = login("Manager"), assistant.new_state()
    talk(s, "evershine")
    cid = chats.save(mgr, None, s, [("user", "evershine")])
    talk(s, "rerollable steel scrap")
    assert chats.save(mgr, cid, s, [("user", "x")]) == cid
    assert [c.title for c in chats.list_chats(mgr)] == ["EVERSHINE METALS: REROLLABLE STEEL SCRAP (not saved yet)"]
    state, log = chats.load(mgr, cid)
    assert state["values"]["commodity"] == "REROLLABLE STEEL SCRAP" and log == [["user", "x"]]
    assert chats.list_chats(login("Clerk")) == []
    with pytest.raises(LookupError):
        chats.load(login("Clerk"), cid)


def test_an_old_chat_takes_newer_values_and_keeps_typed_payment_terms():
    mgr, s = login("Manager"), assistant.new_state()
    talk(s, *ANSWERS, "skip", "save")
    sid = s["shipment_id"]
    shipments.update_contract(mgr, sid, unit_price="450", payment_terms="My own terms")   # Documents page
    talk(s, "change quantity to 60")
    v = shipments.get_view(mgr, sid)
    assert str(v.unit_price) == "450" and v.payment_terms == "My own terms" and v.quantity_kg == 60000
    assert s["values"]["unit_price"] == "450"


def test_changing_a_detail_updates_the_standard_payment_sentence():
    s = assistant.new_state()
    talk(s, *ANSWERS, "skip", "save", "change price to 500")
    assert "Being USD 27,000.00" in shipments.get_view(login("Manager"), s["shipment_id"]).payment_terms
