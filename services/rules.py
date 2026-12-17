"""Layer 1: deterministic, blocking checks (ARCHITECTURE.md section 9, PRD "Validation").

Every rule is a pure function over a CheckContext (canonical shipment data + the per-document
snapshots). No database, no LLM. A rule returns a list of Finding; an empty list means it passed.
`run_all` returns one RuleResult per rule so the UI can show every rule with its pass/fail state.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Callable

from services import calc, fields, iso6346

CENT = Decimal("0.01")
WEIGHT_DOCS = ("INV", "PL", "PSIC", "F6", "F9", "COO")


@dataclass
class CheckContext:
    data: dict                                   # canonical data (services.snapshot.build_data)
    docs: dict[str, dict] = field(default_factory=dict)   # "SC","PI","INV","PL","CL:<no>","CTR:<no>",...
    number_check: tuple[int, int] | None = None  # (last issued seq, seq about to be issued)
    expect: frozenset[str] = frozenset()         # doc types that must exist per container (CL, CTR)

    def of(self, doc_type: str) -> list[tuple[str, dict]]:
        return [(k, v) for k, v in self.docs.items() if k.split(":")[0] == doc_type]


@dataclass(frozen=True)
class Finding:
    rule: str
    message: str
    fields: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleResult:
    rule: str
    label: str
    findings: tuple[Finding, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.findings


Rule = Callable[[CheckContext], list[Finding]]
REGISTRY: dict[str, tuple[str, Rule]] = {}


def rule(rule_id: str, label: str):
    def deco(fn: Rule) -> Rule:
        REGISTRY[rule_id] = (label, fn)
        return fn
    return deco


# ---- helpers ------------------------------------------------------------------------------------

def _dec(v) -> Decimal | None:
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


def _date(v) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        return None


def _norm(v) -> str:
    """Whitespace/case/dash-insensitive text comparison."""
    s = str(v or "").replace("–", "-").replace("—", "-")
    return " ".join(s.upper().split()).rstrip(".")


def _norm_alnum(v) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def _empty(v) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _eq_money(a, b) -> bool:
    a, b = _dec(a), _dec(b)
    return a is not None and b is not None and abs(a - b) < CENT


def _mt(kg) -> str:
    return f"{calc.kg_to_mt(kg):,.3f} MT"


# ---- 1. money -----------------------------------------------------------------------------------

@rule("contract_value", "Contract value = quantity x unit price (2 dp)")
def contract_value(ctx: CheckContext) -> list[Finding]:
    d, out = ctx.data, []
    qty, price = _dec(d.get("contract_qty_kg")), _dec(d.get("unit_price"))
    if qty is None or price is None:
        return out
    expected = calc.contract_value(qty, price)
    for key, val in [("data", d.get("contract_value")), *[(k, s.get("contract_value")) for k, s in ctx.docs.items()
                                                           if "contract_value" in s]]:
        if not _eq_money(val, expected):
            where = () if key == "data" else (key,)
            out.append(Finding("contract_value",
                               f"Contract value {val} should be {expected} ({_mt(qty)} x {price})",
                               ("contract_value",), where))
    return out


@rule("advance", "Advance not above contract value and matches its %")
def advance(ctx: CheckContext) -> list[Finding]:
    d, out = ctx.data, []
    cv, amt, pct = _dec(d.get("contract_value")), _dec(d.get("advance_amount")), _dec(d.get("advance_pct"))
    if amt is not None and cv is not None and amt > cv:
        out.append(Finding("advance", f"Advance {amt} is greater than the contract value {cv}",
                           ("advance_amount",)))
    if pct is not None:
        if not (Decimal("0") < pct <= Decimal("100")):
            out.append(Finding("advance", f"Advance % {pct} must be between 0 and 100", ("advance_pct",)))
        elif amt is not None and cv is not None and not _eq_money(amt, calc.money(cv * pct / 100)):
            out.append(Finding("advance", f"Advance {amt} does not match {pct}% of {cv} "
                                          f"({calc.money(cv * pct / 100)})", ("advance_amount", "advance_pct")))
    return out


@rule("invoice_value", "Invoice value = total net weight x unit price")
def invoice_value(ctx: CheckContext) -> list[Finding]:
    out = []
    for key, s in ctx.of("INV"):
        tn, price = _dec(s.get("total_net_kg")), _dec(s.get("unit_price"))
        if tn is None or price is None:
            continue
        expected = calc.invoice_value(tn, price)
        if not _eq_money(s.get("invoice_value"), expected):
            out.append(Finding("invoice_value",
                               f"Invoice value {s.get('invoice_value')} should be {expected} "
                               f"({_mt(tn)} x {price})", ("invoice_value",), (key,)))
    return out


@rule("tolerance", "Net weight within contract quantity +/- tolerance")
def tolerance(ctx: CheckContext) -> list[Finding]:
    d = ctx.data
    qty, tol, tn = _dec(d.get("contract_qty_kg")), _dec(d.get("tolerance_pct")), _dec(d.get("total_net_kg"))
    if qty is None or tol is None or not d.get("containers") or tn is None:
        return []
    lo, hi = calc.tolerance_range_kg(qty, tol)
    if not (lo <= tn <= hi):
        return [Finding("tolerance",
                        f"Total net {_mt(tn)} is outside {_mt(lo)} to {_mt(hi)} "
                        f"({_mt(qty)} +/- {tol}%)", ("total_net_kg", "contract_qty_kg"))]
    return []


# ---- 2. weights and containers ------------------------------------------------------------------

@rule("weight_totals", "Container weights = PL = INV = Form 6/9 = COO totals")
def weight_totals(ctx: CheckContext) -> list[Finding]:
    d, out = ctx.data, []
    conts = d.get("containers") or []
    if not conts:
        return out
    gross, net = calc.totals(conts)
    if _dec(d.get("total_net_kg")) != net:
        out.append(Finding("weight_totals", f"Shipment total net {d.get('total_net_kg')} is not the sum of "
                                            f"its containers ({net})", ("total_net_kg",)))
    live = {c["container_no"]: (calc.D(c["gross_kg"]), calc.D(c["net_kg"])) for c in conts}
    for dt in WEIGHT_DOCS:
        for key, s in ctx.of(dt):
            if _dec(s.get("total_net_kg")) != net:
                out.append(Finding("weight_totals",
                                   f"{key} total net {s.get('total_net_kg')} differs from the container "
                                   f"sum {net}", ("total_net_kg",), (key,)))
            if dt in ("PL", "PSIC") and "total_gross_kg" in s and _dec(s["total_gross_kg"]) != gross:
                out.append(Finding("weight_totals",
                                   f"{key} total gross {s['total_gross_kg']} differs from the container "
                                   f"sum {gross}", ("total_gross_kg",), (key,)))
            for row in s.get("containers", []):
                cur = live.get(row["container_no"])
                if cur is None:
                    out.append(Finding("weight_totals", f"{key} lists container {row['container_no']} "
                                                        f"which is not in the shipment", ("containers",), (key,)))
                elif _dec(row.get("net_kg")) != cur[1] or ("gross_kg" in row and _dec(row["gross_kg"]) != cur[0]):
                    out.append(Finding("weight_totals", f"{key} weight for {row['container_no']} is out of "
                                                        f"date", ("containers",), (key,)))
    return out


@rule("gross_net", "Net <= gross for every container and package")
def gross_net(ctx: CheckContext) -> list[Finding]:
    out = []
    for c in ctx.data.get("containers", []):
        g, n = _dec(c.get("gross_kg")), _dec(c.get("net_kg"))
        if g is not None and n is not None and n > g:
            out.append(Finding("gross_net", f"Container {c['container_no']}: net {n} is above gross {g}",
                               ("containers",)))
    for no, rows in ctx.data.get("_bags", {}).items():
        for r in rows:
            g, n = _dec(r.get("gross_kg")), _dec(r.get("net_kg"))
            if g is not None and n is not None and n > g:
                out.append(Finding("gross_net", f"Container {no} package {r.get('sn')}: net {n} is above "
                                                f"gross {g}", ("bags",)))
    return out


@rule("container_count", "Containers entered = booking volume")
def container_count(ctx: CheckContext) -> list[Finding]:
    b, conts, out = ctx.data.get("_booking") or {}, ctx.data.get("containers", []), []
    if b.get("count") is not None and len(conts) != int(b["count"]):
        out.append(Finding("container_count",
                           f"{len(conts)} container(s) entered but the booking is for {b['count']}",
                           ("containers",)))
    if b.get("size"):
        bad = [c["container_no"] for c in conts if str(c.get("size")) != str(b["size"])]
        if bad:
            out.append(Finding("container_count", f"Container size is not {b['size']}' for {', '.join(bad)}",
                               ("containers",)))
    return out


@rule("iso6346", "Container numbers: ISO 6346 format and check digit")
def iso_6346(ctx: CheckContext) -> list[Finding]:
    return [Finding("iso6346", f"Container number {c['container_no']} is not a valid ISO 6346 number "
                               f"(4 letters + 7 digits, correct check digit)", ("containers",))
            for c in ctx.data.get("containers", []) if not iso6346.is_valid(c["container_no"])]


@rule("duplicates", "No container or seal number repeated")
def duplicates(ctx: CheckContext) -> list[Finding]:
    out = []
    conts = ctx.data.get("containers", [])
    for label, key in (("container", "container_no"), ("seal", "seal_no")):
        seen: dict[str, int] = {}
        for c in conts:
            v = _norm(c.get(key))
            if v:
                seen[v] = seen.get(v, 0) + 1
        out += [Finding("duplicates", f"Duplicate {label} number {v}", ("containers",))
                for v, n in seen.items() if n > 1]
    return out


@rule("seals", "Every container has a seal")
def seals(ctx: CheckContext) -> list[Finding]:
    return [Finding("seals", f"Container {c['container_no']} has no seal number", ("containers",))
            for c in ctx.data.get("containers", []) if not _norm(c.get("seal_no"))]


# ---- 3. cross-document consistency --------------------------------------------------------------

def _consistency(ctx: CheckContext, rule_id: str, names: list[str], only_docs=None, alnum=False) -> list[Finding]:
    norm = _norm_alnum if alnum else _norm
    out = []
    for name in names:
        values: dict[str, str] = {}
        if name in ctx.data and (only_docs is None):
            values["master data"] = norm(ctx.data[name])
        for key, s in ctx.docs.items():
            if name in s and (only_docs is None or key.split(":")[0] in only_docs):
                values[key] = norm(s[name])
        if len(set(values.values())) > 1:
            groups: dict[str, list[str]] = {}
            for k, v in values.items():
                groups.setdefault(v, []).append(k)
            detail = "; ".join(f"{', '.join(k)}: '{v}'" for v, k in groups.items())
            out.append(Finding(rule_id, f"{name} differs between documents ({detail})", (name,),
                               tuple(k for k in values if k != "master data")))
    return out


@rule("party_consistency", "Buyer name, address, IEC, GST identical on every document")
def party_consistency(ctx: CheckContext) -> list[Finding]:
    return _consistency(ctx, "party_consistency", fields.load()["consistency"]["party"])


@rule("commodity_consistency", "Commodity and HS code identical on every document")
def commodity_consistency(ctx: CheckContext) -> list[Finding]:
    c = fields.load()["consistency"]["commodity"]
    # hyphen / spacing in a description (RE-ROLLABLE vs REROLLABLE) is formatting, not a mismatch
    return (_consistency(ctx, "commodity_consistency", [c[0]], alnum=True)
            + _consistency(ctx, "commodity_consistency", [c[1]], alnum=True))


@rule("voyage_consistency", "Vessel and ports identical on INV, PL, CL")
def voyage_consistency(ctx: CheckContext) -> list[Finding]:
    return _consistency(ctx, "voyage_consistency", fields.load()["consistency"]["voyage"],
                        only_docs=set(fields.load()["voyage_docs"]))


@rule("sc_pi_consistency", "SC and PI agree on commodity, quantity, price and value")
def sc_pi_consistency(ctx: CheckContext) -> list[Finding]:
    sc, pi = ctx.docs.get("SC"), ctx.docs.get("PI")
    if not sc or not pi:
        return []
    out = []
    for name, alnum in (("commodity_description", True), ("unit_price", False), ("contract_value", False),
                        ("contract_qty_kg", False), ("buyer_name", False)):
        a, b = sc.get(name), pi.get(name)
        same = (_norm_alnum(a) == _norm_alnum(b)) if alnum else (
            _eq_money(a, b) if name != "buyer_name" else _norm(a) == _norm(b))
        if not same:
            out.append(Finding("sc_pi_consistency", f"{name}: SC says '{a}' but PI says '{b}'", (name,),
                               ("SC", "PI")))
    return out


# ---- 4. completeness, dates, numbers, gates ------------------------------------------------------

@rule("required_fields", "Every template field filled (or marked NA)")
def required_fields(ctx: CheckContext) -> list[Finding]:
    out = []
    cfg = fields.fields()
    for key, snap in ctx.docs.items():
        dt = key.split(":")[0]
        for name in fields.fields_for(dt):
            f = cfg[name]
            if f.get("optional"):
                continue
            if f["source"] == "number":
                continue  # issued on Confirm; a draft shows "Number on confirm"
            if dt == "CTR" and name == "bags" and snap.get("bag_count", 0) == 0:
                out.append(Finding("required_fields", f"{key}: no package lines entered", (name,), (key,)))
                continue
            v = snap.get(name)
            if name not in snap or _empty(v):
                out.append(Finding("required_fields", f"{key}: '{f['label']}' is empty", (name,), (key,)))
    return out


@rule("dates", "Document dates not before contract / booking; ETD not before booking")
def dates(ctx: CheckContext) -> list[Finding]:
    d, out = ctx.data, []
    sc, etd = _date(d.get("sc_date")), _date(d.get("etd"))
    b = (d.get("_booking") or {})
    booking = _date(b.get("date"))
    for key, s in ctx.docs.items():
        dd = _date(s.get("doc_date"))
        if dd is None:
            continue
        if sc and dd < sc:
            out.append(Finding("dates", f"{key} dated {dd} is before the contract date {sc}",
                               ("doc_date",), (key,)))
        if booking and key.split(":")[0] not in ("SC", "PI") and dd < booking:
            out.append(Finding("dates", f"{key} dated {dd} is before the booking date {booking}",
                               ("doc_date",), (key,)))
    if etd and booking and etd < booking:
        out.append(Finding("dates", f"ETD {etd} is before the booking date {booking}", ("etd",)))
    return out


@rule("number_sequence", "Number about to be issued = last issued + 1")
def number_sequence(ctx: CheckContext) -> list[Finding]:
    if ctx.number_check is None:
        return []
    last, nxt = ctx.number_check
    if nxt != last + 1:
        return [Finding("number_sequence", f"Next number {nxt} is not last issued ({last}) + 1")]
    return []


@rule("bl_required", "B/L number present before Form 6, Form 9 and COO")
def bl_required(ctx: CheckContext) -> list[Finding]:
    gated = [k for k in ctx.docs if k.split(":")[0] in ("F6", "F9", "COO")]
    if gated and _empty(ctx.data.get("bl_number")):
        return [Finding("bl_required", "Bill of Lading number is required before Forms 6, 9 and the COO",
                        ("bl_number",), tuple(gated))]
    return []


@rule("ctr_arithmetic", "CTR rows: net = gross - tare, count and totals agree with the container")
def ctr_arithmetic(ctx: CheckContext) -> list[Finding]:
    out = []
    live = {c["container_no"]: c for c in ctx.data.get("containers", [])}
    for key, s in ctx.of("CTR"):
        bags = s.get("bags", [])
        for r in bags:
            if _dec(r.get("net_kg")) != calc.bag_net(r["gross_kg"], r["tare_kg"]):
                out.append(Finding("ctr_arithmetic", f"{key} row {r.get('sn')}: net {r.get('net_kg')} is not "
                                                     f"gross {r['gross_kg']} - tare {r['tare_kg']}", ("bags",), (key,)))
        if s.get("bag_count") != len(bags):
            out.append(Finding("ctr_arithmetic", f"{key}: package count {s.get('bag_count')} but "
                                                 f"{len(bags)} rows", ("bag_count",), (key,)))
        g, n = calc.totals(bags)
        t = sum((calc.D(r["tare_kg"]) for r in bags), Decimal("0"))
        for name, val in (("bag_gross_total", g), ("bag_tare_total", t), ("bag_net_total", n)):
            if _dec(s.get(name)) != val:
                out.append(Finding("ctr_arithmetic", f"{key}: {name} {s.get(name)} should be {val}",
                                   (name,), (key,)))
        c = live.get(s.get("container_no"))
        if c is not None and n != _dec(c["net_kg"]):
            out.append(Finding("ctr_arithmetic", f"{key}: package net total {n} differs from the container's "
                                                 f"net weight {c['net_kg']}", ("bag_net_total",), (key,)))
    return out


@rule("document_set", "Customs letter (and CTR for packed cargo) for every container")
def document_set(ctx: CheckContext) -> list[Finding]:
    out = []
    conts = [c["container_no"] for c in ctx.data.get("containers", [])]
    need = set(ctx.expect)
    if "CTR" in need and ctx.data.get("packing") != "Bags":
        need.discard("CTR")  # loose cargo skips the CTR
    for dt in sorted(need):
        have = {k.split(":", 1)[1] for k, _ in ctx.of(dt) if ":" in k}
        for no in conts:
            if no not in have:
                out.append(Finding("document_set", f"Missing {dt} for container {no}", ("containers",)))
    return out


# ---- runner -------------------------------------------------------------------------------------

def run_all(ctx: CheckContext, only: set[str] | None = None) -> list[RuleResult]:
    results = []
    for rule_id, (label, fn) in REGISTRY.items():
        if only is not None and rule_id not in only:
            continue
        results.append(RuleResult(rule_id, label, tuple(fn(ctx))))
    return results


def failures(results: list[RuleResult]) -> list[Finding]:
    return [f for r in results for f in r.findings]
