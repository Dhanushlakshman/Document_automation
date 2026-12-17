import pytest
from sqlalchemy import select

from db.models import AppUser, Tenant
from services import auth
from services.db import session_scope

CREDS = {
    "Clerk": ("clerk@firstrecycling.example", "clerk-demo-123"),
    "Manager": ("manager@firstrecycling.example", "manager-demo-123"),
    "Owner": ("owner@firstrecycling.example", "owner-demo-123"),
    "Tenant Admin": ("admin@firstrecycling.example", "admin-demo-123"),
}


@pytest.mark.parametrize("role", CREDS)
def test_login_success_returns_role_and_tenant(db_url, role):
    user = auth.sign_in(*CREDS[role])
    assert user is not None and user.role == role
    with session_scope() as s:
        assert user.tenant_id == s.scalar(select(Tenant.id))


def test_email_is_case_and_space_insensitive(db_url):
    assert auth.sign_in("  CLERK@firstrecycling.example ", "clerk-demo-123") is not None


def test_wrong_password_rejected(db_url):
    assert auth.sign_in(CREDS["Manager"][0], "wrong") is None


def test_unknown_user_rejected(db_url):
    assert auth.sign_in("nobody@x.com", "clerk-demo-123") is None


def test_blank_credentials_rejected(db_url):
    assert auth.sign_in("", "") is None


def test_inactive_user_cannot_login(db_url):
    with session_scope() as s:
        s.scalar(select(AppUser).where(AppUser.role == "Clerk")).is_active = False
    assert auth.sign_in(*CREDS["Clerk"]) is None


def test_get_user_is_tenant_scoped(db_url):
    user = auth.sign_in(*CREDS["Clerk"])
    with session_scope() as s:
        assert auth.get_user(s, user.tenant_id, user.id) is not None
        assert auth.get_user(s, user.tenant_id + 1, user.id) is None


def test_permission_matrix_matches_prd(db_url):
    u = lambda r: auth.CurrentUser(1, 1, "e", "n", r)  # noqa: E731
    assert not auth.can(u("Clerk"), "confirm") and auth.can(u("Clerk"), "enter_data")
    assert auth.can(u("Manager"), "confirm") and auth.can(u("Manager"), "edit_masters")
    assert auth.can(u("Owner"), "confirm")            # PRD: the Owner can confirm
    assert not auth.can(u("Owner"), "enter_data")     # ...but cannot edit
    assert not auth.can(u("Owner"), "start_shipment")
    assert not auth.can(u("Clerk"), "ask") and auth.can(u("Owner"), "ask")
    assert not auth.can(u("Manager"), "admin") and auth.can(u("Tenant Admin"), "admin")
    assert not auth.can(None, "fetch_own")


def test_permissions_are_per_tenant_and_changeable(db_url):
    from db.models import RolePermission
    clerk = auth.sign_in(*CREDS["Clerk"])
    assert not auth.can(clerk, "confirm")
    with session_scope() as s:  # a tenant admin lets Clerks confirm
        s.add(RolePermission(tenant_id=clerk.tenant_id, role="Clerk", permission="confirm"))
    assert auth.can(auth.sign_in(*CREDS["Clerk"]), "confirm")
    assert not auth.can(auth.sign_in(*CREDS["Owner"]), "enter_data")


def test_require_role(db_url):
    clerk = auth.sign_in(*CREDS["Clerk"])
    manager = auth.sign_in(*CREDS["Manager"])
    assert auth.require_role(manager, "Manager", "Owner") is manager
    with pytest.raises(auth.PermissionDenied):
        auth.require_role(clerk, "Manager")
    with pytest.raises(auth.PermissionDenied):
        auth.require_role(None, "Manager")
    with pytest.raises(auth.PermissionDenied):
        auth.require_permission(clerk, "confirm")
    assert auth.require_permission(manager, "confirm") is manager
