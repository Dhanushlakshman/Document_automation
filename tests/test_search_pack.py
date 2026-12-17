"""Stage 8: ZIP pack, FTS5 search, vetted questions."""
import io
import zipfile
from datetime import date

import pytest

from helpers import login, shipment_id
from services import documents, pack, qa, search, shipments, workflow
from services.auth import PermissionDenied
from services.errors import ValidationError, WorkflowError
from services.db import session_scope
from db.models import AppUser, Party, Shipment, Tenant
from sqlalchemy import select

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


# ---- pack ---------------------------------------------------------------------------------------

def test_pack_contains_confirmed_documents_in_pdf_and_word_and_a_manifest(sid):
    mgr = login("Manager")
    with pytest.raises(WorkflowError, match="no confirmed"):
        pack.build_pack(mgr, sid)
    _confirm(sid, "contract", "invoice")
    name, data = pack.build_pack(mgr, sid)
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert name.startswith("Shipment-pack_") and name.endswith(".zip")
    assert "PDF/EVERSHINE-METALS_REROLLABLE-STEEL-SCRAP_SC_SC2026-113.pdf" in names and "Word/EVERSHINE-METALS_REROLLABLE-STEEL-SCRAP_PI_PI2026-113.docx" in names
    assert any(n.endswith("_INV_2612-01.pdf") for n in names) and "MANIFEST.txt" in names
    manifest = zipfile.ZipFile(io.BytesIO(data)).read("MANIFEST.txt").decode()
    assert "SC2026-113" in manifest and "Confirmed" in manifest


def test_pack_shows_only_the_current_revision(sid):
    clerk, mgr = login("Clerk"), login("Manager")
    _confirm(sid, "contract")
    workflow.amend(clerk, sid, "contract", "price change")
    workflow.submit_step(clerk, sid, "contract")
    workflow.confirm_step(mgr, sid, "contract")
    names = zipfile.ZipFile(io.BytesIO(pack.build_pack(mgr, sid)[1])).namelist()
    assert any("_SC_SC2026-113_Rev1." in n for n in names) and not any("_SC_SC2026-113." in n for n in names)


# ---- search -------------------------------------------------------------------------------------

def test_search_finds_a_shipment_by_container_vessel_and_buyer(sid):
    mgr = login("Manager")
    for q, kind in (("BMOU2252750", "shipment"), ("XIN HANG ZHOU", "shipment"), ("evershine", "shipment")):
        hits = search.search(mgr, q)
        assert any(h.kind == kind and h.shipment_id == sid for h in hits), q


def test_search_finds_documents_by_number_after_confirm(sid):
    mgr = login("Manager")
    assert not [h for h in search.search(mgr, "SC2026-113") if h.kind == "document"]
    _confirm(sid, "contract")
    hits = search.search(mgr, "SC2026-113")
    assert any(h.kind == "document" and "Sales Contract" in h.title for h in hits)


def test_search_index_follows_edits_and_removals(sid):
    clerk = login("Clerk")
    shipments.save_container(clerk, sid, container_no="TCNU1234565", gross_kg="100", net_kg="90")
    assert search.search(clerk, "TCNU1234565")
    cid = [c for c in shipments.get_view(clerk, sid).containers if c.container_no == "TCNU1234565"][0].id
    shipments.delete_container(clerk, sid, cid)
    assert not search.search(clerk, "TCNU1234565")


def test_search_is_tenant_isolated_and_respects_fetch_own(sid):
    mgr = login("Manager")
    with session_scope() as s:
        other = Tenant(name="Other Co", uen="X1")
        s.add(other)
        s.flush()
        buyer = Party(tenant_id=other.id, name="OTHERBUYER ZETA", address="x", country="IN")
        s.add(buyer)
        s.flush()
    assert not search.search(mgr, "ZETA")
    owner = login("Owner")                                   # fetch_any: sees the (clerk-created or seeded) shipment
    assert search.search(owner, "evershine")
    clerk = login("Clerk")
    with session_scope() as s:
        s.scalar(select(Shipment).where(Shipment.id == sid)).created_by = None   # no longer the clerk's own
    assert not search.search(clerk, "evershine")
    assert search.search(mgr, "evershine")


def test_search_input_is_sanitised(sid):
    mgr = login("Manager")
    assert isinstance(search.search(mgr, 'evershine" OR 1=1 --'), list)     # quotes cannot break out of the match
    for bad in ("", "   ", '"""'):
        with pytest.raises(ValidationError):
            search.search(mgr, bad)
    search.search(mgr, "a* NEAR(b c) -d ^e")                 # FTS operators are quoted, never executed


# ---- vetted questions ---------------------------------------------------------------------------

def test_last_issued_number_question(sid):
    mgr = login("Manager")
    a = qa.ask(mgr, "What is the last SC number?")
    assert a.query == "last_issued_number" and "none yet" in a.summary and "Next: SC2026-113" in a.summary
    _confirm(sid, "contract")
    b = qa.ask(mgr, "latest sales contract number")
    assert "issued by this system: SC2026-113" in b.summary and "Next: SC2026-114" in b.summary


def test_waiting_for_bl_question(sid):
    mgr = login("Manager")
    assert qa.ask(mgr, "which shipments are waiting for B/L?").rows == ()
    _confirm(sid, "contract", "invoice", "loading")
    a = qa.ask(mgr, "which shipments are waiting for B/L?")
    assert a.query == "shipments_waiting_bl" and len(a.rows) == 1 and a.rows[0]["buyer"] == "EVERSHINE METALS"


def test_price_to_buyer_on_a_date(sid):
    mgr = login("Manager")
    a = qa.ask(mgr, "what is the price to Evershine on 2026-12-01?")
    assert a.query == "price_to_buyer" and "400.00" in a.summary
    assert "No contract" in qa.ask(mgr, "what is the price to Evershine on 2026-01-01?").summary
    assert "No contract" in qa.ask(mgr, "what is the price to Nobody Ltd on 2026-12-01?").summary


def test_fetch_document_by_number_and_unknown_question(sid):
    mgr = login("Manager")
    _confirm(sid, "contract")
    a = qa.ask(mgr, "fetch SC2026-113")
    assert a.query == "find_documents" and a.rows[0]["type"] == "SC" and a.rows[0]["status"] == "Confirmed"
    assert qa.ask(mgr, "tell me a joke") is None


def test_ask_needs_the_ask_permission(sid):
    with pytest.raises(PermissionDenied):
        qa.ask(login("Clerk"), "last SC number")
