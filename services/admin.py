"""Tenant Admin screens: numbering patterns and the role / permission table. Needs the 'admin' permission."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from db.models import ROLES, NumberSeries, RolePermission
from services import audit, numbering
from services.auth import ACTIONS, CurrentUser, load_permissions, require_permission
from services.db import session_scope
from services.errors import ValidationError


def list_series(user: CurrentUser) -> list[dict]:
    require_permission(user, "admin")
    with session_scope() as s:
        out = []
        for row in s.scalars(select(NumberSeries).where(NumberSeries.tenant_id == user.tenant_id)
                             .order_by(NumberSeries.series_code)):
            out.append({"series": row.series_code, "pattern": row.pattern, "reset_rule": row.reset_rule,
                        "counter": row.current_value, "linked_to": row.linked_series or "",
                        "last_issued": numbering.last_issued(s, user.tenant_id, row.series_code) or "",
                        "next_3": numbering.preview_next(s, user.tenant_id, row.series_code, count=3)})
        return out


def preview_pattern(user: CurrentUser, series: str, pattern: str, on_date: date | None = None) -> list[str]:
    """What the next three numbers would look like with `pattern`. Changes nothing."""
    require_permission(user, "admin")
    try:
        with session_scope() as s:
            return numbering.preview_next(s, user.tenant_id, series, count=3, on_date=on_date, pattern=pattern)
    except numbering.NumberingError as e:
        raise ValidationError(str(e)) from None


def change_series(user: CurrentUser, series: str, *, pattern: str | None = None, reset_rule: str | None = None,
                  start_number: int | None = None, confirmed: bool = False) -> dict:
    require_permission(user, "admin")
    try:
        with session_scope() as s:
            row = numbering.update_series(s, user.tenant_id, series, actor_id=user.id, pattern=pattern,
                                          reset_rule=reset_rule, start_number=start_number, confirmed=confirmed)
            return {"series": row.series_code, "pattern": row.pattern, "reset_rule": row.reset_rule,
                    "counter": row.current_value}
    except numbering.NumberingError as e:
        raise ValidationError(str(e)) from None


def permission_matrix(user: CurrentUser) -> dict[str, frozenset[str]]:
    require_permission(user, "admin")
    with session_scope() as s:
        return {r: load_permissions(s, user.tenant_id, r) for r in ROLES}


def set_role_permissions(user: CurrentUser, role: str, actions: set[str] | frozenset[str]) -> frozenset[str]:
    """Replace one role's permissions. Takes effect at each person's next sign-in."""
    require_permission(user, "admin")
    if role not in ROLES:
        raise ValidationError(f"Unknown role '{role}'")
    unknown = set(actions) - set(ACTIONS)
    if unknown:
        raise ValidationError(f"Unknown permissions: {', '.join(sorted(unknown))}")
    if role == "Tenant Admin" and "admin" not in actions:
        raise ValidationError("Tenant Admin must keep the 'admin' permission, or nobody could change it back")
    with session_scope() as s:
        before = sorted(load_permissions(s, user.tenant_id, role))
        for r in s.scalars(select(RolePermission).where(RolePermission.tenant_id == user.tenant_id,
                                                        RolePermission.role == role)):
            s.delete(r)
        s.flush()
        for a in sorted(actions):
            s.add(RolePermission(tenant_id=user.tenant_id, role=role, permission=a))
        s.flush()
        audit.log(s, user.tenant_id, user.id, "admin.set_permissions", "role_permission", None,
                  {"role": role, "permissions": before}, {"role": role, "permissions": sorted(actions)})
        return frozenset(actions)
