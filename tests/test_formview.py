"""The per-document form shown beside the chat."""
import pytest

from helpers import login
from services import assistant, fields, formview, llm

ANSWERS = ["evershine", "rerollable steel scrap", "52.6", "400", "10", "EX-YARD", "100", "loose", "20", "12.10.2026"]


@pytest.fixture(autouse=True)
def _db(db_url, monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: None)


def rows(state, doc_type, sid=None):
    return dict(formview.form_rows(login("Manager"), doc_type, state, sid))


def chat(*messages):
    s = assistant.new_state()
    for m in messages:
        assistant.handle(login("Manager"), s, m)
    return s


def test_every_document_has_its_own_field_list():
    s = assistant.new_state()
    for doc in formview.DOC_NAMES:
        assert len(rows(s, doc)) == len(fields.fields_for(doc))


def test_form_fills_while_chatting_and_says_where_the_rest_comes_from():
    r = rows(chat("evershine", "rerollable steel scrap", "52.6"), "SC")
    assert r["Buyer name"] == "EVERSHINE METALS" and r["Unit price (per MT)"] == "(not answered yet)"
    assert r["Sales contract no."] == "(given when a Manager confirms)"
    f6 = rows(assistant.new_state(), "F6")
    assert f6["Bill of Lading no."] == "(add on Shipment page, tab 4)"


def test_saved_shipment_shows_values_and_each_document_has_separate_files():
    s = chat(*ANSWERS, "BMOU2252750, S1, 26300, 26300", "done", "save")
    sid = s["shipment_id"]
    assert rows(s, "SC", sid)["Contract value"] == "21040.00"
    assert rows(s, "PL", sid)["Containers"] == "BMOU2252750"
    assert formview.document_files(login("Manager"), sid, "SC") == []
    assistant.make_drafts(login("Manager"), s)
    for doc in ("SC", "PI"):
        assert [d.doc_type for d in formview.document_files(login("Manager"), sid, doc)] == [doc]
    assert formview.document_files(login("Manager"), sid, "INV") == []
