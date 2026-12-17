"""Streamlit AppTest: the real app.py and pages, driven headlessly."""
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def app(db_url):
    st.cache_resource.clear()
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()


def _login(at, email, pw):
    at.text_input(key="login_email").set_value(email)
    at.text_input(key="login_password").set_value(pw)
    at.button[0].click().run()
    return at


def _set(at, user_id, role):
    for k, v in dict(user_id=user_id, tenant_id=1, role=role, full_name="x", email="x").items():
        at.session_state[k] = v


def test_login_page_renders(app):
    assert not app.exception
    assert [t.value for t in app.title] == ["Export Document Automation"]
    assert len(app.text_input) == 2


def test_bad_login_shows_error(app):
    _login(app, "manager@firstrecycling.example", "nope")
    assert [e.value for e in app.error] == ["Invalid email or password."]
    assert "user_id" not in app.session_state


@pytest.mark.parametrize("role,email,pw", [
    ("Clerk", "clerk@firstrecycling.example", "clerk-demo-123"),
    ("Manager", "manager@firstrecycling.example", "manager-demo-123"),
    ("Owner", "owner@firstrecycling.example", "owner-demo-123"),
])
def test_good_login_shows_role(app, role, email, pw):
    _login(app, email, pw)
    assert not app.exception
    assert app.session_state["role"] == role
    assert any(role in s.value for s in app.success)


def test_dashboard_requires_login(db_url):
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "pages" / "1_Dashboard.py"), default_timeout=30).run()
    assert not at.exception
    assert any("sign in" in w.value.lower() for w in at.warning)
    assert len(at.dataframe) == 0


def test_dashboard_shows_demo_shipment_and_role_capabilities(db_url):
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "pages" / "1_Dashboard.py"), default_timeout=30)
    _set(at, 2, "Manager")
    at.run()
    assert not at.exception
    row = at.dataframe[0].value.iloc[0]
    assert row["Reference"] == "2610-13" and row["Buyer"] == "EVERSHINE METALS"
    assert row["Net MT"] == "52.220"
    text = [m.value for m in at.markdown]
    assert "✅ Confirm and issue numbers" in text
    assert "⛔ Enter step data" not in text  # manager can enter data
    assert "⛔ Admin settings" in text


def test_clerk_cannot_see_confirm_capability(db_url):
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "pages" / "1_Dashboard.py"), default_timeout=30)
    _set(at, 1, "Clerk")
    at.run()
    assert "⛔ Confirm and issue numbers" in [m.value for m in at.markdown]


def test_pages_do_not_import_db_or_models():
    for f in [ROOT / "app.py", ROOT / "ui_common.py", *(ROOT / "pages").glob("*.py")]:
        src = f.read_text(encoding="utf-8")
        assert "db.models" not in src and "session_scope" not in src and "sqlalchemy" not in src, f.name


# ---- Stage 4: the shipment wizard, driven through the real page ---------------------------------------

def _wizard(role, user_id):
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "pages" / "3_Shipment.py"), default_timeout=60)
    from services import auth
    from helpers import CREDS
    u = auth.sign_in(*CREDS[role])
    for k, v in dict(user_id=u.id, tenant_id=u.tenant_id, role=u.role, full_name=u.full_name, email=u.email,
                     permissions=sorted(u.permissions)).items():
        at.session_state[k] = v
    return at.run()


def _click(at, key):
    at.button(key=key).click().run()
    return at


def test_wizard_requires_login(db_url):
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "pages" / "3_Shipment.py"), default_timeout=30).run()
    assert any("sign in" in w.value.lower() for w in at.warning) and len(at.tabs) == 0


def test_clerk_wizard_generate_submit_but_no_confirm(db_url):
    at = _wizard("Clerk", 1)
    assert not at.exception and len(at.tabs) == 4
    assert at.button(key="conf_contract").disabled                 # a Clerk cannot confirm
    assert not at.button(key="gen_contract").disabled
    _click(at, "gen_contract")
    assert not at.exception and any("Drafts generated" in s.value for s in at.success)
    _click(at, "sub_contract")
    assert any("ready for confirmation" in s.value for s in at.success)
    assert at.button(key="conf_contract").disabled


def test_manager_confirms_and_the_numbers_show_up(db_url):
    clerk = _wizard("Clerk", 1)
    _click(clerk, "gen_contract")
    _click(clerk, "sub_contract")
    at = _wizard("Manager", 2)
    assert not at.button(key="conf_contract").disabled
    _click(at, "conf_contract")
    assert not at.exception
    assert any("SC2026-113" in s.value and "PI2026-113" in s.value for s in at.success), [s.value for s in at.success]
    assert at.button(key="conf_contract").disabled                  # now locked
    assert at.button(key="gen_contract").disabled


def test_owner_wizard_can_confirm_but_not_generate(db_url):
    at = _wizard("Owner", 3)
    assert at.button(key="gen_contract").disabled and at.button(key="sub_contract").disabled
    assert not at.button(key="conf_contract").disabled              # enabled; the service blocks until submitted
    _click(at, "conf_contract")
    assert [e.value for e in at.error] and "Generate" in at.error[0].value


def test_confirming_the_invoice_step_before_the_contract_is_refused(db_url):
    at = _wizard("Manager", 2)
    assert at.button(key="gen_invoice").disabled                    # step 2 is locked until step 1 is confirmed


def test_blocked_checks_show_the_failing_rule(db_url):
    from db.models import Party
    from services.db import session_scope
    from sqlalchemy import select
    with session_scope() as s:
        s.scalar(select(Party)).iec = ""
    at = _wizard("Clerk", 1)
    _click(at, "sub_contract")
    assert any("Blocked by checks" in e.value for e in at.error)
    assert any("IEC" in c.value for c in at.caption)


def test_shipments_page_only_lists_shipments(db_url):
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "pages" / "2_Shipments.py"), default_timeout=30)
    from services import auth
    from helpers import CREDS
    u = auth.sign_in(*CREDS["Manager"])
    for k, v in dict(user_id=u.id, tenant_id=u.tenant_id, role=u.role, full_name=u.full_name, email=u.email,
                     permissions=sorted(u.permissions)).items():
        at.session_state[k] = v
    at.run()
    assert not at.exception and at.dataframe[0].value.iloc[0]["Buyer"] == "EVERSHINE METALS"
    assert not any(b.label == "Create shipment" for b in at.button)    # the chat is the only way
    owner = AppTest.from_file(str(ROOT / "pages" / "2_Shipments.py"), default_timeout=30)
    o = auth.sign_in(*CREDS["Owner"])
    for k, v in dict(user_id=o.id, tenant_id=o.tenant_id, role=o.role, full_name=o.full_name, email=o.email,
                     permissions=sorted(o.permissions)).items():
        owner.session_state[k] = v
    owner.run()
    assert not owner.exception and not any(sh.label == "Create shipment" for sh in owner.button)


def test_wizard_container_form_adds_a_container_and_rejects_a_bad_number(db_url):
    at = _wizard("Clerk", 1)
    for k, v in dict(k_no="BMOU2252751", k_seal="S9", k_gross="100", k_net="90").items():
        at.text_input(key=k).set_value(v)
    next(b for b in at.button if b.label == "Add container").click().run()
    assert any("ISO 6346" in e.value for e in at.error)
    at.text_input(key="k_no").set_value("TCNU1234565")
    next(b for b in at.button if b.label == "Add container").click().run()
    assert not at.exception and any("Container saved" in s.value for s in at.success)


def test_wizard_bl_form_and_owner_cannot_edit(db_url):
    at = _wizard("Clerk", 1)
    next(b for b in at.text_input if b.key.startswith("bl_no_")).set_value("SWNSINKAT26005296")
    at.button(key="save_bl").click().run()
    assert any("B/L number saved" in s.value for s in at.success)
    owner = _wizard("Owner", 3)
    assert owner.button(key="save_bl").disabled


def test_wizard_bag_entry_for_bag_cargo(db_url):
    from db.models import Shipment
    from services.db import session_scope
    from sqlalchemy import select
    with session_scope() as s:
        s.scalar(select(Shipment)).packing = "Bags"
    at = _wizard("Clerk", 1)
    cid = at.selectbox(key="bag_container").value
    at.text_area(key=f"bag_text_{cid}_0").set_value("100 2\n200 2")
    at.button(key="save_bags").click().run()
    assert not at.exception and any("Packages saved" in s.value for s in at.success)
    at.text_area(key=f"bag_text_{cid}_2").set_value("5")                 # now 2 rows exist -> new key
    at.button(key="save_bags").click().run()
    assert any("Line 1" in e.value for e in at.error)


# ---- Stage 8 pages ------------------------------------------------------------------------------

def _page(name, role):
    st.cache_resource.clear()
    from services import auth
    from helpers import CREDS
    at = AppTest.from_file(str(ROOT / "pages" / name), default_timeout=60)
    u = auth.sign_in(*CREDS[role])
    for k, v in dict(user_id=u.id, tenant_id=u.tenant_id, role=u.role, full_name=u.full_name, email=u.email,
                     permissions=sorted(u.permissions)).items():
        at.session_state[k] = v
    return at.run()


def test_admin_page_is_closed_to_clerk_and_owner_but_open_to_admin_and_manager(db_url):
    for role in ("Clerk", "Owner"):
        at = _page("5_Admin.py", role)
        assert any("Access denied" in e.value for e in at.error), role
    adm = _page("5_Admin.py", "Tenant Admin")
    assert not adm.exception and len(adm.tabs) == 4
    mgr = _page("5_Admin.py", "Manager")
    assert not mgr.exception and [t.label for t in mgr.tabs] == ["Buyers", "Commodities"]


def test_admin_can_change_numbering_through_the_page(db_url):
    at = _page("5_Admin.py", "Tenant Admin")
    at.selectbox(key="adm_series").select("SC").run()
    at.text_input(key="adm_start_SC").set_value("700")
    at.button(key="adm_save_series").click().run()
    assert not at.exception and any("Numbering saved" in s.value for s in at.success)
    from services import admin
    from helpers import login
    assert {r["series"]: r for r in admin.list_series(login("Tenant Admin"))}["SC"]["next_3"][0] == "SC2026-700"


def test_wizard_amend_flow_through_the_page(db_url):
    from helpers import login, shipment_id
    from services import documents, workflow
    sid = shipment_id()
    clerk, mgr = login("Clerk"), login("Manager")
    documents.generate_step(clerk, sid, "contract")
    workflow.submit_step(clerk, sid, "contract")
    workflow.confirm_step(mgr, sid, "contract")
    at = _wizard("Clerk", 1)
    assert at.button(key="amend_step") is not None
    at.button(key="amend_step").click().run()
    assert any("reason" in e.value.lower() for e in at.error)
    at.text_input(key="tool_reason").set_value("buyer changed the price")
    at.button(key="amend_step").click().run()
    assert not at.exception and any("Amendment opened" in s.value for s in at.success)
    assert not at.button(key="gen_contract").disabled              # editable again


def test_wizard_shows_review_notes_and_lets_a_person_dismiss_them(db_url):
    from helpers import login as login_as, shipment_id
    from services import shipments
    sid = shipment_id()
    shipments.update_contract(login_as("Clerk"), sid,
                              payment_terms="Buyer shall pay 100% payment (Being USD 39,420.00) now")
    at = _wizard("Clerk", 1)
    _click(at, "sub_contract")
    assert any("payment_amount" in m.value for m in at.markdown)
    btn = next(b for b in at.button if b.label == "Dismiss")
    btn.click().run()
    assert not at.exception and any("Note dismissed" in s.value for s in at.success)
    assert not any(b.label == "Dismiss" for b in at.button)


# ---- chat assistant and interactive dashboard ---------------------------------------------------

def test_chat_page_asks_changes_and_saves(db_url):
    at = _page("0_Assistant.py", "Manager")
    assert not at.exception and "Who is the buyer?" in at.chat_message[0].markdown[0].value

    def say(text):
        at.chat_input[0].set_value(text).run()
        assert not at.exception
        return at.chat_message[-1].markdown[0].value

    for answer in ("evershine", "rerollable steel scrap", "54", "400"):
        say(answer)
    assert "How many tons" in say("change quantity")
    assert "tolerance" in say("60").lower()                        # carries on where it was
    for answer in ("10", "EX-YARD", "100", "loose", "20", "today", "skip"):
        say(answer)
    assert "Saved as shipment" in say("save")
    at.button(key="chat_drafts").click().run()
    assert "ready" in at.chat_message[-1].markdown[0].value


def test_chat_page_quick_reply_buttons_and_role_block(db_url):
    at = _page("0_Assistant.py", "Clerk")
    at.button(key="quick_EVERSHINE METALS").click().run()
    assert "What goods" in at.chat_message[-1].markdown[0].value
    assert any("cannot start" in i.value for i in _page("0_Assistant.py", "Owner").info)


def test_dashboard_metrics_and_filters(db_url):
    at = _page("1_Dashboard.py", "Manager")
    assert not at.exception
    assert [m.label for m in at.metric][0] == "Shipments" and at.metric[0].value == "1"
    at.multiselect(key="dash_status").select("Draft").run()
    assert not at.exception and at.metric[0].value == "1"


def test_assistant_document_filter_changes_the_table(app):
    _login(app, "clerk@firstrecycling.example", "clerk-demo-123")
    app.switch_page("pages/0_Assistant.py").run()
    for doc, title in (("F9", "Form 9"), ("INV", "Commercial Invoice"), ("COO", "Certificate of Origin")):
        app.session_state["doc_filter"] = doc
        app.run()
        assert not app.exception
        assert title in [h.value for h in app.subheader]
        app.selectbox[0].set_value(app.selectbox[0].options and 1).run()     # the seeded demo shipment
        assert not app.exception


def test_new_commodity_keeps_its_origin_statement(app):
    _login(app, "manager@firstrecycling.example", "manager-demo-123")
    app.switch_page("pages/5_Admin.py").run()
    for key, value in dict(c_desc="TEST SCRAP", c_hs="72044900", c_itc="7204", c_basel="B1010",
                           c_type="Unshredded", c_origin="TEST ORIGIN").items():
        app.text_input(key=key).set_value(value)
    next(b for b in app.button if b.label == "Add commodity").click().run()
    assert not app.exception
    from services import masters
    from helpers import login
    added = next(c for c in masters.list_commodities(login("Manager")) if c.description == "TEST SCRAP")
    assert added.origin_text == "TEST ORIGIN"


def test_admin_can_edit_and_delete_a_commodity_through_the_page(app):
    from helpers import login
    from services import masters
    new = masters.save_commodity(login("Manager"), description="COPPER SCRAP", hs_code="74040000")
    _login(app, "manager@firstrecycling.example", "manager-demo-123")
    app.switch_page("pages/5_Admin.py").run()
    app.selectbox(key="edit_commodity").set_value(new).run()
    app.text_input(key=f"ec_{new}_basel_no").set_value("B1010")
    app.button(key=f"FormSubmitter:form_ec_{new}-Save changes").click().run()
    assert not app.exception
    assert next(c for c in masters.list_commodities(login("Manager")) if c.id == new).basel_no == "B1010"
    app.checkbox(key=f"sure_ec_{new}").check().run()
    app.button(key=f"del_ec_{new}").click().run()
    assert not app.exception
    assert all(c.id != new for c in masters.list_commodities(login("Manager")))


def test_menu_has_clear_names_and_no_search_page(app):
    assert not (ROOT / "pages" / "4_Search.py").exists()
    _login(app, "clerk@firstrecycling.example", "clerk-demo-123")
    assert not app.exception
    assert [t.value for t in app.title] == ["Welcome, Demo Clerk"]
    for page in ("0_Assistant", "3_Shipment", "1_Dashboard", "2_Shipments"):
        app.switch_page(f"pages/{page}.py").run()
        assert not app.exception, page


def test_chat_history_survives_a_new_sign_in_and_can_be_reopened(app):
    _login(app, "manager@firstrecycling.example", "manager-demo-123")
    app.switch_page("pages/0_Assistant.py").run()
    app.chat_input(key="chat_text").set_value("evershine").run()
    first = app.session_state["chat_id"]
    app.button(key="chat_restart").click().run()
    assert app.session_state["chat_state"]["values"] == {}
    next(b for b in app.selectbox if b.key.startswith("chat_pick_")).set_value(first).run()
    assert not app.exception and app.session_state["chat_state"]["values"] == {"buyer": "EVERSHINE METALS"}
    del app.session_state["chat_owner"]                     # like signing in again
    app.run()
    assert app.session_state["chat_id"] == first


def test_documents_page_stays_on_the_chosen_shipment_after_its_status_changes(app):
    from helpers import login
    from services import shipments, workflow, documents
    mgr = login("Manager")
    first = shipments.list_views(mgr)[0]
    newer = shipments.create_shipment(
        mgr, buyer_id=first.buyer_id, commodity_id=first.commodity_id, quantity_kg=1000, unit_price="1",
        tolerance_pct="10", incoterm="EX-YARD", payment_terms="x", advance_pct=None, packing="Loose",
        container_size="20", sc_date=first.sc_date)
    _login(app, "manager@firstrecycling.example", "manager-demo-123")
    app.session_state["shipment_id"] = first.id
    app.switch_page("pages/3_Shipment.py").run()
    documents.generate_step(mgr, first.id, "contract")
    workflow.submit_step(mgr, first.id, "contract")          # the label text of this shipment changes
    workflow.confirm_step(mgr, first.id, "contract")
    app.run()
    assert not app.exception and app.session_state["shipment_id"] == first.id != newer



def test_contract_terms_box_shows_70_as_70_and_10_as_10(app):
    from helpers import login
    from services import shipments
    mgr = login("Manager")
    sid = shipments.list_views(mgr)[0].id
    shipments.update_contract(mgr, sid, quantity_kg="70000", tolerance_pct="10")
    _login(app, "manager@firstrecycling.example", "manager-demo-123")
    app.session_state["shipment_id"] = sid
    app.switch_page("pages/3_Shipment.py").run()
    assert next(b for b in app.text_input if b.key.startswith("c_qty_")).value == "70" and next(b for b in app.text_input if b.key.startswith("c_tol_")).value == "10"
    shipments.update_contract(mgr, sid, quantity_kg="52600")
    app.run()
    assert next(b for b in app.text_input if b.key.startswith("c_qty_")).value == "52.6"


def test_zip_button_is_always_visible_and_includes_drafts_on_request(app):
    from helpers import login
    from services import documents, shipments
    mgr = login("Manager")
    sid = shipments.list_views(mgr)[-1].id                      # the demo shipment, nothing generated yet
    _login(app, "manager@firstrecycling.example", "manager-demo-123")
    app.session_state["shipment_id"] = sid
    app.switch_page("pages/3_Shipment.py").run()
    assert not app.exception and app.button(key="dl_zip_off").disabled
    documents.generate_step(mgr, sid, "contract")
    app.checkbox(key=f"zip_drafts_{sid}").check().run()
    assert not app.exception and not any(b.key == "dl_zip_off" for b in app.button)


def test_chat_shows_the_pdf_upload_box_only_after_the_contract_is_confirmed(app):
    from helpers import login
    from services import assistant, chats, documents, workflow
    mgr = login("Manager")
    s = assistant.new_state()
    for m in ["evershine", "rerollable steel scrap", "54", "400", "10", "EX-YARD", "100", "loose", "20", "today",
              "skip", "save"]:
        assistant.handle(mgr, s, m)
    chats.save(mgr, None, s, [("assistant", "hi")])
    _login(app, "manager@firstrecycling.example", "manager-demo-123")
    app.switch_page("pages/0_Assistant.py").run()
    assert not app.exception and not app.get("file_uploader")
    sid = s["shipment_id"]
    for fn in (documents.generate_step, workflow.submit_step, workflow.confirm_step):
        fn(mgr, sid, "contract")
    app.run()
    assert not app.exception and len(app.get("file_uploader")) == 1
    assert [b.label for b in app.button if b.key == "chat_drafts"] == []
