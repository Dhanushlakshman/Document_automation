"""Calculations and formatting. Decimal only (CLAUDE.md rule 4); totals are always calculated."""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable

KG_PER_MT = Decimal("1000")
CENT = Decimal("0.01")


def D(value) -> Decimal:
    if isinstance(value, float):
        raise TypeError("Use Decimal or str, not float")
    return value if isinstance(value, Decimal) else Decimal(str(value))


def kg_to_mt(kg) -> Decimal:
    return D(kg) / KG_PER_MT


def mt_to_kg(mt) -> Decimal:
    return D(mt) * KG_PER_MT


def money(value) -> Decimal:
    return D(value).quantize(CENT, rounding=ROUND_HALF_UP)


def contract_value(qty_kg, unit_price) -> Decimal:
    """quantity (MT) x unit price (per MT), rounded to 2 decimals."""
    return money(kg_to_mt(qty_kg) * D(unit_price))


def invoice_value(total_net_kg, unit_price) -> Decimal:
    """actual total net weight (MT) x contract unit price."""
    return contract_value(total_net_kg, unit_price)


def tolerance_range_kg(qty_kg, tolerance_pct) -> tuple[Decimal, Decimal]:
    q, t = D(qty_kg), D(tolerance_pct)
    return q - q * t / 100, q + q * t / 100


def totals(rows: Iterable[dict], gross="gross_kg", net="net_kg") -> tuple[Decimal, Decimal]:
    g = n = Decimal("0")
    for r in rows:
        g += D(r[gross])
        n += D(r[net])
    return g, n


def bag_net(gross, tare) -> Decimal:
    return D(gross) - D(tare)


# ---- formatting (how the client's documents print values) -------------------------------------

def fmt_mt(kg, places: int = 3) -> str:
    """26300 kg -> '26.300'."""
    return f"{kg_to_mt(kg):.{places}f}"


def fmt_kg(kg, places: int = 3) -> str:
    """52220 kg -> '52,220.000'."""
    return f"{D(kg):,.{places}f}"


def fmt_money(value) -> str:
    return f"{money(value):,.2f}"


def fmt_hs(hs8: str, style: str) -> str:
    """Store 8 digits once; print per document: plain 72044900 | dash 7204-4900 | dot 7204.4900."""
    hs8 = (hs8 or "").replace("-", "").replace(".", "").strip()
    if style == "dash":
        return f"{hs8[:4]}-{hs8[4:]}"
    if style == "dot":
        return f"{hs8[:4]}.{hs8[4:]}"
    return hs8


def fmt_date(d: date | None, style: str = "dot") -> str:
    """dot -> 19.10.2026 (PL, CL, COO) | slash -> 19/10/2026 (Forms 6, 9) | dmy-mon -> 02-Dec-2026."""
    if d is None:
        return ""
    if style == "slash":
        return d.strftime("%d/%m/%Y")
    if style == "dmy-mon":
        return d.strftime("%d-%b-%Y")
    return d.strftime("%d.%m.%Y")
