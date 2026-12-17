from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, DBAPIError

from db.models import (AppUser, Document, NumberIssue, Shipment, ShipmentContainer, Tenant)
from services import db as dbmod


def _doc(session, **kw):
    sh = session.scalar(select(Shipment))
    d = Document(tenant_id=sh.tenant_id, shipment_id=sh.id, doc_type=kw.pop("doc_type", "PL"),
                 revision=kw.pop("revision", 0), field_snapshot={"a": 1}, **kw)
    session.add(d)
    session.flush()
    return d


def test_document_revision_unique(session):
    _doc(session)
    with pytest.raises(IntegrityError):
        _doc(session)


def test_document_new_revision_allowed(session):
    _doc(session)
    _doc(session, revision=1)


def test_number_unique_per_tenant_series(session):
    tid = session.scalar(select(Tenant.id))
    session.add(NumberIssue(tenant_id=tid, series="SC", number="SC2026-113", seq=113))
    session.flush()
    session.add(NumberIssue(tenant_id=tid, series="SC", number="SC2026-113", seq=113))
    with pytest.raises(IntegrityError):
        session.flush()


def test_number_issue_rows_cannot_be_changed_or_deleted(session):
    tid = session.scalar(select(Tenant.id))
    session.add(NumberIssue(tenant_id=tid, series="SC", number="SC2026-113", seq=113))
    session.flush()
    with pytest.raises(DBAPIError, match="never"):
        session.execute(text("UPDATE number_issue SET number='X'"))
    with pytest.raises(DBAPIError, match="never"):
        session.execute(text("DELETE FROM number_issue"))


def test_confirmed_document_cannot_be_updated(session):
    d = _doc(session, status="Confirmed", number="INV-1")
    with pytest.raises(DBAPIError, match="immutable"):
        session.execute(text("UPDATE document SET field_snapshot='{}' WHERE id=:i"), {"i": d.id})
    with pytest.raises(DBAPIError, match="immutable"):
        session.execute(text("UPDATE document SET status='Draft' WHERE id=:i"), {"i": d.id})
    with pytest.raises(DBAPIError, match="cannot be deleted"):
        session.execute(text("DELETE FROM document WHERE id=:i"), {"i": d.id})


def test_confirmed_document_can_only_become_superseded(session):
    d = _doc(session, status="Confirmed", number="INV-1")
    session.execute(text("UPDATE document SET status='Superseded' WHERE id=:i"), {"i": d.id})


def test_draft_document_still_editable(session):
    d = _doc(session)
    session.execute(text("UPDATE document SET number='X' WHERE id=:i"), {"i": d.id})


def test_container_unique_per_shipment(session):
    sh = session.scalar(select(Shipment))
    session.add(ShipmentContainer(tenant_id=sh.tenant_id, shipment_id=sh.id, container_no="BMOU2252750",
                                  gross_kg=Decimal("1"), net_kg=Decimal("1")))
    with pytest.raises(IntegrityError):
        session.flush()


def test_user_email_unique_per_tenant_and_role_checked(session):
    u = session.scalar(select(AppUser))
    session.add(AppUser(tenant_id=u.tenant_id, email=u.email, full_name="x", password_hash="x", role="Clerk"))
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()
    session.add(AppUser(tenant_id=u.tenant_id, email="z@x.com", full_name="x", password_hash="x", role="Janitor"))
    with pytest.raises(IntegrityError):
        session.flush()


def test_float_money_is_rejected(session):
    sh = session.scalar(select(Shipment))
    sh.unit_price = 400.5
    with pytest.raises(Exception, match="Decimal"):
        session.flush()
