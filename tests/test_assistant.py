"""Chat assistant: ask one by one, change anything at any time, review, save. The LLM is faked."""
from decimal import Decimal

import pytest

from helpers import login
from services import assistant, documents, llm, shipments, workflow

ANSWERS = ["evershine", "rerollable steel scrap", "54", "400", "10", "EX-YARD", "100", "loose", "20", "12.10.2026"]
REAL_CHAT_JSON = llm.chat_json


@pytest.fixture(autouse=True)
def _db(db_url, monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: None)          # default: no model


def talk(state, *messages, role="Manager"):
    user, reply = login(role), ""
    for m in messages:
        reply = assistant.handle(user, state, m)
    return reply


def fake(monkeypatch, action, **changes):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: {
        "action": action, "changes": [{"field": f, "value": v} for f, v in changes.items()]})


def test_asks_one_by_one_then_reviews_and_saves():
    s = assistant.new_state()
    assert assistant.current_field(s) == "buyer"
    talk(s, *ANSWERS)
    assert assistant.stage(s) == "containers"
    talk(s, "BMOU2252750, SWEN 09052, 26300, 26300", "done")
    assert assistant.stage(s) == "review" and s["shipment_id"] is None       # nothing saved yet
    assert ("Contract value (USD)", "21,600.00") in assistant.summary(s)
    reply = talk(s, "save")
    v = shipments.get_view(login("Manager"), s["shipment_id"])
    assert "Saved as shipment" in reply and v.unit_price == Decimal("400") and len(v.containers) == 1
    assert "Being USD 21,600.00" in v.payment_terms


def test_change_an_earlier_answer_then_carry_on_where_you_were():
    s = assistant.new_state()
    talk(s, "evershine", "rerollable steel scrap", "54", "400")
    assert assistant.current_field(s) == "tolerance_pct"
    talk(s, "change quantity")
    assert assistant.current_field(s) == "quantity_mt"
    reply = talk(s, "60")
    assert s["values"]["quantity_mt"] == "60" and "was 54" in reply
    assert assistant.current_field(s) == "tolerance_pct"                     # back to where we were


def test_change_with_value_in_one_message():
    s = assistant.new_state()
    talk(s, "evershine", "rerollable steel scrap", "54", "400", "sorry, I want to change the price to 410")
    assert s["values"]["unit_price"] == "410" and assistant.current_field(s) == "tolerance_pct"


def test_review_edit_then_returns_to_review():
    s = assistant.new_state()
    talk(s, *ANSWERS, "skip")
    talk(s, "change price", "420")
    assert assistant.stage(s) == "review" and s["values"]["unit_price"] == "420"


def test_bad_values_are_explained_and_asked_again():
    s = assistant.new_state()
    assert "don't know that buyer" in talk(s, "Nobody Ltd") and assistant.current_field(s) == "buyer"
    talk(s, "evershine", "rerollable steel scrap")
    assert "I need a number" in talk(s, "a lot") and "quantity_mt" not in s["values"]
    talk(s, *ANSWERS[2:])
    assert "not a valid container" in talk(s, "BMOU2252751, S1, 100, 100") and s["containers"] == []


def test_help_show_back_and_start_over_needs_a_yes():
    s = assistant.new_state()
    talk(s, "evershine", "rerollable steel scrap", "54", "400")
    assert "How much more or less" in talk(s, "what is tolerance?")
    assert "EVERSHINE METALS" in talk(s, "show summary")
    talk(s, "back")
    assert assistant.current_field(s) == "unit_price"
    talk(s, "400")
    talk(s, "start over")
    assert s["values"]                                                       # not wiped yet
    talk(s, "yes")
    assert s["values"] == {}


def test_model_reads_free_sentences_including_several_values(monkeypatch):
    s = assistant.new_state()
    fake(monkeypatch, "set", buyer="evershine metals", quantity_mt="54", unit_price="400")
    talk(s, "we sell to evershine metals, about 54 tons at 400 dollars")
    assert s["values"] == {"buyer": "EVERSHINE METALS", "quantity_mt": "54", "unit_price": "400"}
    assert assistant.current_field(s) == "commodity"


def test_values_the_model_invents_are_ignored(monkeypatch):
    s = assistant.new_state()
    talk(s, "evershine", "rerollable steel scrap")
    fake(monkeypatch, "set", quantity_mt="54", unit_price="999")
    talk(s, "the usual amount please, 54 or so")
    assert s["values"]["quantity_mt"] == "54" and "unit_price" not in s["values"]


def test_model_cannot_save_or_wipe_by_itself(monkeypatch):
    s = assistant.new_state()
    talk(s, *ANSWERS, "skip")
    fake(monkeypatch, "confirm")
    talk(s, "hmm let me think about it")
    assert s["shipment_id"] is None
    fake(monkeypatch, "cancel")
    talk(s, "hmm maybe not")
    assert s["values"]


def test_change_after_saving_updates_the_shipment_until_confirmed():
    s = assistant.new_state()
    talk(s, *ANSWERS, "skip", "save")
    talk(s, "change price to 410")
    assert shipments.get_view(login("Manager"), s["shipment_id"]).unit_price == Decimal("410")
    assistant.make_drafts(login("Manager"), s)
    assert {d.doc_type for d in documents.list_documents(login("Manager"), s["shipment_id"])} == {"SC", "PI"}
    workflow.submit_step(login("Manager"), s["shipment_id"], "contract")
    workflow.confirm_step(login("Manager"), s["shipment_id"], "contract")
    reply = talk(s, "change price to 500")
    assert "confirmed" in reply and s["values"]["unit_price"] == "410"


def test_owner_cannot_save_through_the_chat():
    s = assistant.new_state()
    reply = talk(s, *ANSWERS, "skip", "save", role="Owner")
    assert "lacks permission" in reply and s["shipment_id"] is None


def test_broken_or_absent_ollama_returns_nothing_instead_of_crashing(monkeypatch):
    monkeypatch.setattr(llm, "chat_json", REAL_CHAT_JSON)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("LLM_ENABLED", "1")
    assert llm.chat_json("s", "u", {}, timeout=2) is None and llm.status()[0] is False


def test_duplicate_master_names_are_refused_and_spaces_are_trimmed():
    from services import masters
    user = login("Manager")
    masters.save_commodity(user, description=" ALUMINIUM SCRAP\t", hs_code="76020000", itc_hs="\t7602")
    added = next(c for c in masters.list_commodities(user) if c.description == "ALUMINIUM SCRAP")
    assert added.itc_hs == "7602"
    with pytest.raises(ValueError, match="already exists"):
        masters.save_commodity(user, description="aluminium scrap", hs_code="76020000")
    with pytest.raises(ValueError, match="already exists"):
        masters.save_buyer(user, name="Evershine Metals ")


def test_two_old_records_with_one_name_do_not_break_the_chat(monkeypatch):
    from services import masters
    user = login("Manager")
    real = masters.list_commodities(user)
    monkeypatch.setattr(masters, "list_commodities", lambda u: real + real)
    s = assistant.new_state()
    talk(s, "evershine")
    names = assistant.suggestions(user, s)
    assert len(names) == len(set(names))
    talk(s, real[0].description)
    assert s["values"]["commodity"] == real[0].description


def test_edit_and_delete_masters_but_never_one_a_shipment_uses():
    from services import masters
    user = login("Manager")
    new = masters.save_commodity(user, description="COPPER SCRAP", hs_code="74040000")
    masters.save_commodity(user, commodity_id=new, basel_no="B1010")
    assert next(c for c in masters.list_commodities(user) if c.id == new).basel_no == "B1010"
    used_c = next(c for c in masters.list_commodities(user) if c.id != new)
    used_b = masters.list_buyers(user)[0]
    for delete, record in ((masters.delete_commodity, used_c.id), (masters.delete_buyer, used_b.id)):
        with pytest.raises(ValueError, match="used by"):
            delete(user, record)
    s = assistant.new_state()
    talk(s, "evershine", "copper scrap")
    masters.delete_commodity(user, new)
    assert all(c.id != new for c in masters.list_commodities(user))
    talk(s, "show summary")                                  # the chat forgets the deleted goods
    assert "commodity" not in s["values"]
    with pytest.raises(Exception, match="permission"):
        masters.delete_buyer(login("Clerk"), used_b.id)


def test_typing_a_new_buyer_in_a_saved_chat_says_to_start_a_new_one():
    s = assistant.new_state()
    talk(s, *ANSWERS, "skip", "save")
    assert "Start a new chat" in talk(s, "evershine")


def test_hosted_open_source_model_is_used_only_with_complete_https_settings(monkeypatch):
    monkeypatch.setattr(llm, "chat_json", REAL_CHAT_JSON)
    seen = {}

    def fake(url, body, headers, timeout):
        seen.update(url=url, body=body, auth=headers.get("Authorization"))
        return {"choices": [{"message": {"content": '{"action": "set", "changes": []}'}}]}

    monkeypatch.setattr(llm, "_request", fake)
    for k, v in dict(LLM_ENABLED="1", LLM_PROVIDER="openai", LLM_BASE_URL="https://api.example.com/v1",
                     LLM_API_KEY="secret-key", LLM_MODEL="llama-test").items():
        monkeypatch.setenv(k, v)
    assert llm.chat_json("system", "hello", {"type": "object"}) == {"action": "set", "changes": []}
    assert seen["url"] == "https://api.example.com/v1/chat/completions" and seen["auth"] == "Bearer secret-key"
    assert seen["body"]["model"] == "llama-test" and "JSON schema" in seen["body"]["messages"][0]["content"]
    ok, note = llm.status()
    assert ok and "api.example.com" in note and "secret-key" not in note

    monkeypatch.setenv("LLM_BASE_URL", "http://api.example.com/v1")          # not encrypted: refused
    assert llm.chat_json("s", "u", {}) is None and "https" in llm.status()[1]
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.delenv("LLM_API_KEY")                                         # no key: refused
    assert llm.chat_json("s", "u", {}) is None and not llm.status()[0]
