"""Streamlit glue shared by app.py and pages/. No business logic and no DB access:
it only calls services/ and keeps the logged-in identity in st.session_state."""
from __future__ import annotations

import zlib
from decimal import Decimal

import streamlit as st

from services import auth
from services.errors import ChecksFailed, ValidationError, WorkflowError
from services.db import init_db

SESSION_KEYS = ("user_id", "tenant_id", "role", "full_name", "email", "permissions")


@st.cache_resource(show_spinner="Preparing demo database...")
def boot() -> bool:
    init_db()
    return True


def current_user() -> auth.CurrentUser | None:
    if "user_id" not in st.session_state:
        return None
    return auth.CurrentUser(
        st.session_state["user_id"], st.session_state["tenant_id"],
        st.session_state["email"], st.session_state["full_name"], st.session_state["role"],
        frozenset(st.session_state["permissions"]) if "permissions" in st.session_state else None,
    )


def login(user: auth.CurrentUser) -> None:
    st.session_state.update(user_id=user.id, tenant_id=user.tenant_id, role=user.role,
                            full_name=user.full_name, email=user.email,
                            permissions=sorted(user.permissions or ()))


def logout() -> None:
    for k in SESSION_KEYS:
        st.session_state.pop(k, None)


def require_login(*roles: str) -> auth.CurrentUser:
    """Page guard: stop rendering unless logged in (and in one of `roles`, if given)."""
    boot()
    user = current_user()
    if user is None:
        st.warning("Please sign in on the Home page.")
        st.stop()
    if roles:
        try:
            auth.require_role(user, *roles)
        except auth.PermissionDenied:
            st.error(f"Access denied: this page is for {', '.join(roles)}.")
            st.stop()
    return user


def sidebar_user(user: auth.CurrentUser) -> None:
    with st.sidebar:
        st.write(f"**{user.full_name}**  \n{user.role}")
        st.button("Sign out", on_click=logout)


def action(fn, *args, ok="Done", **kwargs) -> None:
    """Run one service call from a button callback and keep its outcome for the next render.

    Streamlit reruns the whole script on every click, so writes happen only in callbacks and the
    result is shown from session_state afterwards."""
    st.session_state.pop("failed_rules", None)
    try:
        result = fn(*args, **kwargs)
    except ChecksFailed as e:
        st.session_state["flash"] = ("error", f"Blocked by checks: {e}")
        st.session_state["failed_rules"] = e.results
    except (auth.PermissionDenied, WorkflowError, ValidationError, LookupError, FileNotFoundError, ValueError) as e:
        st.session_state["flash"] = ("error", str(e))
    else:
        st.session_state["_last_result"] = result
        msg = ok(result) if callable(ok) else ok
        st.session_state["flash"] = ("success", msg)


def plain(value) -> str:
    """A number for a text box: 70 stays 70, 52.600 becomes 52.6 (never strip the zeros of a whole number)."""
    return format(Decimal(value).normalize(), "f")


def pick_shipment(labels: dict[int, str], label: str = "Shipment") -> int:
    """The shipment list box. The choice is kept in session_state["shipment_id"] so it survives page changes.
    Streamlit remembers a list box choice by its text, and our texts change with the status, so the box
    gets a new key whenever a text changes. Otherwise it jumps to another shipment."""
    ids = list(labels)
    current = st.session_state.get("shipment_id")
    if current not in ids:
        current = ids[0]
    key = f"ship_pick_{current}_{zlib.crc32('|'.join(labels.values()).encode())}"

    def chosen() -> None:
        if st.session_state[key] in ids:
            st.session_state["shipment_id"] = st.session_state[key]

    st.selectbox(label, ids, index=ids.index(current), key=key, format_func=labels.get, on_change=chosen)
    st.session_state["shipment_id"] = current
    return current


def shipment_labels(views) -> dict[int, str]:
    return {v.id: f"#{v.id}  {v.buyer_name}: {v.commodity}, {v.quantity_kg / 1000:,.3f} MT  ({v.status})"
            for v in views}


def show_flash() -> None:
    kind, msg = st.session_state.pop("flash", (None, None))
    if kind == "success":
        st.success(msg)
    elif kind == "error":
        st.error(msg)
    results = st.session_state.pop("failed_rules", None)
    if results:
        show_rules(results, only_failed=True)


def show_rules(results, only_failed: bool = False) -> None:
    for r in results:
        if only_failed and r.ok:
            continue
        st.write(("✅ " if r.ok else "⛔ ") + r.label)
        for f in r.findings:
            st.caption(f"    {f.message}")
