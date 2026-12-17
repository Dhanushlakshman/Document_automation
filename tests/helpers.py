"""Shared test builders (plain functions, importable from any test)."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from db.models import Shipment, Tenant
from db.seed import DEMO_BL_NUMBER
from services import snapshot

DOC_DATE = date(2026, 10, 19)
NUMBERS = {"sc_number": "SC2026-113", "pi_number": "PI2026-113", "invoice_number": "2610-13"}


def golden_ctx(session, *, with_bl=True, doc_types=("SC", "PI", "INV", "PL", "PSIC", "F6", "F9", "COO")):
    """A fully consistent rule context built from the seeded Evershine shipment."""
    from services.rules import CheckContext

    tid = session.scalar(select(Tenant.id))
    sid = session.scalar(select(Shipment.id))
    data = snapshot.build_data(session, tid, sid, numbers=NUMBERS, doc_date=DOC_DATE)
    if with_bl:
        data["bl_number"] = DEMO_BL_NUMBER
    docs = {dt: snapshot.build_snapshot(data, dt) for dt in doc_types}
    for c in data["containers"]:
        docs[f"CL:{c['container_no']}"] = snapshot.build_snapshot(data, "CL", c["container_no"])
    return CheckContext(data=data, docs=docs)


# The aluminium CTR sample (07_Container_CTR_Details.pdf): one container, 17 bags.
CTR_SAMPLE_ROWS = [(1046, 2), (514, 2), (994, 4), (672, 2), (919, 2), (812, 2), (761, 2), (959, 2),
                   (637, 2), (518, 4), (742, 2), (395, 2), (658, 2), (840, 2), (386, 2), (653, 2), (533, 3)]


import re  # noqa: E402
from collections import Counter  # noqa: E402
from pathlib import Path  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "samples" / "First_Recycling_Templates"


def pdf_text(name: str) -> str:
    import pdfplumber
    with pdfplumber.open(SAMPLES / name) as pdf:
        return "\n".join(pg.extract_text() or "" for pg in pdf.pages)


def norm_text(t: str) -> str:
    return re.sub(r"\s+", " ", t.replace(" | ", " ").replace("\u2013", "-").replace("\u2014", "-")).strip()


def tokens(t: str) -> Counter:
    return Counter(norm_text(t).split(" "))


def token_diff(expected: str, actual: str) -> str:
    e, a = tokens(expected), tokens(actual)
    return f"missing from output: {dict(e - a)}; unexpected in output: {dict(a - e)}"


CREDS = {
    "Clerk": ("clerk@firstrecycling.example", "clerk-demo-123"),
    "Manager": ("manager@firstrecycling.example", "manager-demo-123"),
    "Owner": ("owner@firstrecycling.example", "owner-demo-123"),
    "Tenant Admin": ("admin@firstrecycling.example", "admin-demo-123"),
}


def login(role: str):
    from services import auth
    user = auth.sign_in(*CREDS[role])
    assert user is not None
    return user


def shipment_id() -> int:
    from services.db import session_scope
    with session_scope() as s:
        return s.scalar(select(Shipment.id))
