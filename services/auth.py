"""Authentication and role checks. Framework-free: no Streamlit imports."""
from __future__ import annotations

import os
from dataclasses import dataclass

import bcrypt
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import ROLES, AppUser, RolePermission

# Default permission matrix (PRD section 2). Seeded into role_permission per tenant; a Tenant Admin
# can change it. Pages ask `can(user, action)`; they never hard-code roles.
ACTIONS = ("start_shipment", "enter_data", "request_corrections", "confirm", "fetch_own",
           "fetch_any", "ask", "edit_masters", "admin")
DEFAULT_PERMISSIONS: dict[str, frozenset[str]] = {
    "Clerk": frozenset({"start_shipment", "enter_data", "request_corrections", "fetch_own"}),
    "Manager": frozenset({"start_shipment", "enter_data", "request_corrections", "confirm",
                          "fetch_own", "fetch_any", "ask", "edit_masters"}),
    "Owner": frozenset({"confirm", "fetch_own", "fetch_any", "ask"}),
    "Tenant Admin": frozenset(ACTIONS),
}
assert set(DEFAULT_PERMISSIONS) == set(ROLES)
PERMISSIONS = DEFAULT_PERMISSIONS  # backwards-compatible name

_DUMMY_HASH = bcrypt.hashpw(b"dummy", bcrypt.gensalt(rounds=4))


class PermissionDenied(Exception):
    pass


@dataclass(frozen=True)
class CurrentUser:
    id: int
    tenant_id: int
    email: str
    full_name: str
    role: str
    permissions: frozenset[str] | None = None  # None -> role defaults


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=int(os.environ.get("BCRYPT_ROUNDS", "12")))).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


def authenticate(session: Session, email: str, password: str) -> CurrentUser | None:
    """Return the user on success, None on any failure (same cost either way)."""
    email = (email or "").strip().lower()
    users = session.scalars(
        select(AppUser).where(AppUser.email == email, AppUser.is_active.is_(True))
    ).all() if email else []
    if not users:
        bcrypt.checkpw(password.encode(), _DUMMY_HASH)  # equalise timing
        return None
    for u in users:
        if verify_password(password, u.password_hash):
            return _to_current(session, u)
    return None


def load_permissions(session: Session, tenant_id: int, role: str) -> frozenset[str]:
    rows = session.scalars(select(RolePermission.permission).where(
        RolePermission.tenant_id == tenant_id, RolePermission.role == role)).all()
    return frozenset(rows) if rows else DEFAULT_PERMISSIONS.get(role, frozenset())


def _to_current(session: Session, u: AppUser) -> CurrentUser:
    return CurrentUser(u.id, u.tenant_id, u.email, u.full_name, u.role,
                       load_permissions(session, u.tenant_id, u.role))


def can(user: CurrentUser | None, action: str) -> bool:
    if user is None:
        return False
    perms = user.permissions if user.permissions is not None else DEFAULT_PERMISSIONS.get(user.role, frozenset())
    return action in perms


def require_role(user: CurrentUser | None, *roles: str) -> CurrentUser:
    if user is None:
        raise PermissionDenied("Not logged in")
    if user.role not in roles:
        raise PermissionDenied(f"Role '{user.role}' may not do this; needs one of {roles}")
    return user


def require_permission(user: CurrentUser | None, action: str) -> CurrentUser:
    if user is None:
        raise PermissionDenied("Not logged in")
    if not can(user, action):
        raise PermissionDenied(f"Role '{user.role}' lacks permission '{action}'")
    return user


def get_user(session: Session, tenant_id: int, user_id: int) -> CurrentUser | None:
    u = session.scalar(select(AppUser).where(
        AppUser.tenant_id == tenant_id, AppUser.id == user_id, AppUser.is_active.is_(True)))
    return _to_current(session, u) if u else None


def sign_in(email: str, password: str) -> CurrentUser | None:
    """Page-facing login: owns its own session so pages never touch the database."""
    from services.db import session_scope

    with session_scope() as s:
        return authenticate(s, email, password)
