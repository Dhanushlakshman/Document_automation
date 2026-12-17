"""Stage 8: admin screens (numbering patterns, permissions) and the masters they sit beside."""
import pytest
from sqlalchemy import select

from db.models import AuditLog
from helpers import CREDS, login
from services import admin, auth, masters
from services.auth import PermissionDenied
from services.db import session_scope
from services.errors import ValidationError


@pytest.fixture(autouse=True)
def _db(db_url):
    pass


def test_only_tenant_admin_can_use_admin_services():
    for role in ("Clerk", "Manager", "Owner"):
        with pytest.raises(PermissionDenied):
            admin.list_series(login(role))
        with pytest.raises(PermissionDenied):
            admin.set_role_permissions(login(role), "Clerk", {"fetch_own"})


def test_series_listing_shows_pattern_last_and_next_three():
    rows = {r["series"]: r for r in admin.list_series(login("Tenant Admin"))}
    assert rows["SC"]["next_3"][0] == "SC2026-113" and len(rows["SC"]["next_3"]) == 3
    assert rows["PI"]["linked_to"] == "SC" and rows["INV"]["reset_rule"] == "monthly"


def test_pattern_preview_does_not_change_anything_and_rejects_bad_tokens():
    a = login("Tenant Admin")
    out = admin.preview_pattern(a, "SC", "{PREFIX}/{YYYY}/{SEQ:4}")
    assert out[0] == "SC/2026/0113"
    assert {r["series"]: r for r in admin.list_series(a)}["SC"]["pattern"] != "{PREFIX}/{YYYY}/{SEQ:4}"
    with pytest.raises(ValidationError):
        admin.preview_pattern(a, "SC", "{NOPE}")


def test_series_change_is_audited_and_starting_number_applies():
    a = login("Tenant Admin")
    admin.change_series(a, "SC", start_number=500)
    assert {r["series"]: r for r in admin.list_series(a)}["SC"]["next_3"][0] == "SC2026-500"
    with session_scope() as s:
        row = s.scalars(select(AuditLog).where(AuditLog.action == "numbering.update_series")).all()[-1]
        assert row.before["current_value"] == 112 and row.after["current_value"] == 499
    with pytest.raises(ValidationError):
        admin.change_series(a, "SC", start_number=0)


def test_permission_change_takes_effect_at_next_sign_in_and_is_audited():
    a = login("Tenant Admin")
    assert "confirm" not in auth.sign_in(*CREDS["Clerk"]).permissions
    admin.set_role_permissions(a, "Clerk", {"start_shipment", "enter_data", "request_corrections", "fetch_own",
                                             "confirm"})
    assert "confirm" in auth.sign_in(*CREDS["Clerk"]).permissions
    with session_scope() as s:
        assert s.scalar(select(AuditLog).where(AuditLog.action == "admin.set_permissions")) is not None


def test_permission_changes_are_validated_and_admin_cannot_lock_itself_out():
    a = login("Tenant Admin")
    with pytest.raises(ValidationError):
        admin.set_role_permissions(a, "Clerk", {"fly_to_moon"})
    with pytest.raises(ValidationError):
        admin.set_role_permissions(a, "Nobody", {"confirm"})
    with pytest.raises(ValidationError, match="keep the 'admin'"):
        admin.set_role_permissions(a, "Tenant Admin", {"confirm"})


def test_masters_need_edit_masters_permission():
    assert [b.name for b in masters.list_buyers(login("Manager"))] == ["EVERSHINE METALS"]
    with pytest.raises(PermissionDenied):
        masters.save_buyer(login("Clerk"), name="X", address="y", country="IN")
