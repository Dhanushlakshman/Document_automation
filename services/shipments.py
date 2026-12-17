"""Shipment data entry and views. Pages call these; they never touch the database."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Commodity, Document, Party, Shipment, ShipmentContainer
from services import audit, calc
from services.auth import CurrentUser, PermissionDenied, can, require_permission
from services.db import session_scope
from services.errors import ValidationError, WorkflowError

CONTRACT_FIELDS = {"buyer_id", "commodity_id", "quantity_kg", "tolerance_pct", "unit_price", "currency",
                   "incoterm", "payment_terms", "advance_pct", "packing", "container_size", "shipment_term",
                   "sc_date"}


@dataclass(frozen=True)
class ContainerView:
    id: int
    container_no: str
    seal_no: str
    size: str
    gross_kg: Decimal
    net_kg: Decimal
    lot_no: str


@dataclass(frozen=True)
class ShipmentView:
    id: int
    reference: str
    status: str
    buyer_id: int
    buyer_name: str
    commodity_id: int
    commodity: str
    quantity_kg: Decimal
    tolerance_pct: Decimal
    unit_price: Decimal
    currency: str
    contract_value: Decimal
    incoterm: str
    payment_terms: str
    advance_pct: Decimal | None
    advance_amount: Decimal | None
    packing: str
    container_size: str
    shipment_term: str
    sc_date: date | None
    vessel: str
    voyage: str
    etd: date | None
    port_of_loading: str
    port_of_discharge: str
    final_destination: str
    booking_ref: str
    carrier_ref: str
    job_no: str
    eta: date | None
    cut_off: date | None
    booking_count: int | None
    booking_size: str
    booking_issue_date: date | None
    booking_date: date | None
    weight_limit_kg: Decimal | None
    bl_number: str
    created_by: int | None
    containers: tuple[ContainerView, ...] = field(default_factory=tuple)

    @property
    def total_net_kg(self) -> Decimal:
        return sum((c.net_kg for c in self.containers), Decimal("0"))


# ---- helpers shared with documents / workflow --------------------------------------------------

def dec(name: str, value, *, positive: bool = True, allow_zero: bool = False) -> Decimal:
    if isinstance(value, float):
        raise ValidationError(f"{name}: pass a Decimal or text, not a float")
    try:
        d = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, AttributeError):
        raise ValidationError(f"{name}: '{value}' is not a number") from None
    if positive and (d < 0 or (d == 0 and not allow_zero)):
        raise ValidationError(f"{name} must be greater than zero")
    return d


def visible_shipment(session: Session, user: CurrentUser, shipment_id: int) -> Shipment:
    """Tenant filter plus the fetch rule: fetch_any sees every shipment, fetch_own only the user's own."""
    sh = session.scalar(select(Shipment).where(Shipment.tenant_id == user.tenant_id, Shipment.id == shipment_id))
    if sh is None:
        raise LookupError("Shipment not found")
    if not (can(user, "fetch_any") or (can(user, "fetch_own") and sh.created_by == user.id)):
        raise PermissionDenied("You do not have access to this shipment")
    return sh


def view_of(session: Session, sh: Shipment) -> ShipmentView:
    tid = sh.tenant_id
    buyer = session.scalar(select(Party).where(Party.tenant_id == tid, Party.id == sh.buyer_id))
    com = session.scalar(select(Commodity).where(Commodity.tenant_id == tid, Commodity.id == sh.commodity_id))
    conts = session.scalars(select(ShipmentContainer).where(
        ShipmentContainer.tenant_id == tid, ShipmentContainer.shipment_id == sh.id
    ).order_by(ShipmentContainer.id)).all()
    return ShipmentView(
        id=sh.id, reference=sh.reference, status=sh.status, buyer_id=sh.buyer_id,
        buyer_name=buyer.name if buyer else "", commodity_id=sh.commodity_id,
        commodity=com.description if com else "", quantity_kg=sh.quantity_kg,
        tolerance_pct=sh.tolerance_pct, unit_price=sh.unit_price, currency=sh.currency,
        contract_value=sh.contract_value, incoterm=sh.incoterm, payment_terms=sh.payment_terms,
        advance_pct=sh.advance_pct, advance_amount=sh.advance_amount, packing=sh.packing,
        container_size=sh.container_size, shipment_term=sh.shipment_term, sc_date=sh.sc_date,
        vessel=sh.vessel or "", voyage=sh.voyage or "", etd=sh.etd, port_of_loading=sh.port_of_loading or "",
        port_of_discharge=sh.port_of_discharge or "", final_destination=sh.final_destination or "",
        booking_ref=sh.booking_ref or "", carrier_ref=sh.carrier_ref or "", job_no=sh.job_no or "",
        eta=sh.eta, cut_off=sh.cut_off, booking_count=sh.booking_count, booking_size=sh.booking_size or "", booking_issue_date=sh.booking_issue_date,
        booking_date=sh.booking_date,
        weight_limit_kg=sh.weight_limit_kg, bl_number=sh.bl_number or "", created_by=sh.created_by,
        containers=tuple(ContainerView(c.id, c.container_no, c.seal_no, c.size, c.gross_kg, c.net_kg, c.lot_no)
                         for c in conts),
    )


def assert_step_editable(session: Session, tenant_id: int, shipment_id: int, step: str) -> None:
    """Confirmed documents are never updated (CLAUDE.md rule 6): their source data is locked too.

    The step unlocks once an amendment (a newer revision in Draft/Checked) exists."""
    from services.documents import STEP_DOCS
    rows = session.execute(select(Document.doc_type, Document.sub_key, Document.revision, Document.status).where(
        Document.tenant_id == tenant_id, Document.shipment_id == shipment_id,
        Document.doc_type.in_(STEP_DOCS[step]))).all()
    latest: dict[tuple[str, str], tuple[int, str]] = {}
    for dt, sub, rev, status in rows:
        if (dt, sub) not in latest or rev > latest[(dt, sub)][0]:
            latest[(dt, sub)] = (rev, status)
    if any(status == "Confirmed" for _, status in latest.values()):
        raise WorkflowError(f"The {step} documents are already confirmed; amend them to change this data")


# ---- contract data ------------------------------------------------------------------------------

def _contract_values(session: Session, tenant_id: int, f: dict) -> dict:
    out = dict(f)
    for name in ("quantity_kg", "unit_price"):
        if name in out:
            out[name] = dec(name, out[name])
    if "tolerance_pct" in out:
        out["tolerance_pct"] = dec("tolerance_pct", out["tolerance_pct"], allow_zero=True)
        if out["tolerance_pct"] > 100:
            raise ValidationError("tolerance_pct must be between 0 and 100")
    if "advance_pct" in out:
        if out["advance_pct"] in (None, ""):
            out["advance_pct"] = None
        else:
            out["advance_pct"] = dec("advance_pct", out["advance_pct"])
            if out["advance_pct"] > 100:
                raise ValidationError("advance_pct must be between 0 and 100")
    if "packing" in out and out["packing"] not in ("Loose", "Bags"):
        raise ValidationError("packing must be Loose or Bags")
    if "buyer_id" in out and session.scalar(select(Party.id).where(
            Party.tenant_id == tenant_id, Party.id == out["buyer_id"])) is None:
        raise ValidationError("Unknown buyer")
    if "commodity_id" in out and session.scalar(select(Commodity.id).where(
            Commodity.tenant_id == tenant_id, Commodity.id == out["commodity_id"])) is None:
        raise ValidationError("Unknown commodity")
    return out


def _apply_calcs(sh: Shipment) -> None:
    sh.contract_value = calc.contract_value(sh.quantity_kg, sh.unit_price)
    sh.advance_amount = calc.money(sh.contract_value * sh.advance_pct / 100) if sh.advance_pct else None


def create_shipment(user: CurrentUser, *, reference: str | None = None, **f) -> int:
    require_permission(user, "start_shipment")
    missing = {"buyer_id", "commodity_id", "quantity_kg", "unit_price", "sc_date"} - set(f)
    if missing:
        raise ValidationError(f"Missing: {', '.join(sorted(missing))}")
    unknown = set(f) - CONTRACT_FIELDS
    if unknown:
        raise ValidationError(f"Unknown fields: {', '.join(sorted(unknown))}")
    if not isinstance(f["sc_date"], date):
        raise ValidationError("sc_date must be a date")
    with session_scope() as s:
        v = _contract_values(s, user.tenant_id, f)
        buyer = s.scalar(select(Party).where(Party.tenant_id == user.tenant_id, Party.id == v["buyer_id"]))
        sh = Shipment(
            tenant_id=user.tenant_id, reference=(reference or f"{buyer.name} {v['sc_date']:%d.%m.%Y}").strip(),
            buyer_id=v["buyer_id"], consignee_id=v["buyer_id"], commodity_id=v["commodity_id"],
            quantity_kg=v["quantity_kg"], unit_price=v["unit_price"], currency=v.get("currency", "USD"),
            contract_value=Decimal("0"), tolerance_pct=v.get("tolerance_pct", Decimal("10")),
            incoterm=v.get("incoterm", "EX-YARD"), payment_terms=v.get("payment_terms", ""),
            advance_pct=v.get("advance_pct"), packing=v.get("packing", "Loose"),
            container_size=v.get("container_size", "20"), shipment_term=v.get("shipment_term", "Prompt Shipment"),
            sc_date=v["sc_date"], status="Draft", created_by=user.id)
        _apply_calcs(sh)
        s.add(sh)
        s.flush()
        audit.log(s, user.tenant_id, user.id, "shipment.create", "shipment", sh.id, None,
                  {k: str(v) for k, v in f.items()})
        return sh.id


def update_contract(user: CurrentUser, shipment_id: int, **changes) -> ShipmentView:
    require_permission(user, "enter_data")
    unknown = set(changes) - CONTRACT_FIELDS
    if unknown:
        raise ValidationError(f"Unknown fields: {', '.join(sorted(unknown))}")
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        assert_step_editable(s, user.tenant_id, shipment_id, "contract")
        v = _contract_values(s, user.tenant_id, changes)
        before = {k: str(getattr(sh, k)) for k in v}
        for k, val in v.items():
            setattr(sh, k, val)
        _apply_calcs(sh)
        s.flush()
        audit.log(s, user.tenant_id, user.id, "shipment.update_contract", "shipment", sh.id, before,
                  {k: str(x) for k, x in v.items()})
        return view_of(s, sh)


# ---- reads --------------------------------------------------------------------------------------

def get_view(user: CurrentUser, shipment_id: int) -> ShipmentView:
    with session_scope() as s:
        return view_of(s, visible_shipment(s, user, shipment_id))


def list_views(user: CurrentUser) -> list[ShipmentView]:
    with session_scope() as s:
        rows = s.scalars(select(Shipment).where(Shipment.tenant_id == user.tenant_id)
                         .order_by(Shipment.id.desc())).all()
        out = []
        for sh in rows:
            if can(user, "fetch_any") or (can(user, "fetch_own") and sh.created_by == user.id):
                out.append(view_of(s, sh))
        return out


# ---- booking confirmation (Stage 5) -------------------------------------------------------------

BOOKING_FIELDS = {"booking_ref", "job_no", "booking_date", "booking_issue_date", "carrier_ref", "etd", "eta",
                  "cut_off", "vessel", "voyage", "port_of_loading", "port_of_discharge", "final_destination",
                  "booking_count", "booking_size", "weight_limit_kg"}


def _show(v) -> str:
    return "" if v is None else str(v)


def propose_booking(user: CurrentUser, shipment_id: int, filename: str, data: bytes) -> dict:
    """Read an uploaded booking PDF and return the proposed changes. Nothing is applied yet."""
    from services import extract, storage
    require_permission(user, "enter_data")
    found = extract.extract_booking(data)
    f = dict(found["fields"])
    if "job_date" in f:
        f["booking_date"] = f.pop("job_date")
    info = {"booking_commodity": f.pop("booking_commodity", None)}
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        rows = [{"field": k, "before": _show(getattr(sh, k)), "after": _show(v)}
                for k, v in f.items() if k in BOOKING_FIELDS]
        fo = storage.put(s, user.tenant_id, "upload", filename, data)
        audit.log(s, user.tenant_id, user.id, "booking.upload", "shipment", sh.id, None, {"file": filename})
        return {"fields": {k: v for k, v in f.items() if k in BOOKING_FIELDS}, "rows": rows,
                "missing": found["missing"], "file_id": fo.id, "info": info}


def apply_booking(user: CurrentUser, shipment_id: int, fields: dict, file_id: int | None = None) -> ShipmentView:
    require_permission(user, "enter_data")
    unknown = set(fields) - BOOKING_FIELDS
    if unknown:
        raise ValidationError(f"Unknown booking fields: {', '.join(sorted(unknown))}")
    vals = dict(fields)
    for k in ("etd", "eta", "cut_off", "booking_date", "booking_issue_date"):
        if k in vals and vals[k] is not None and not isinstance(vals[k], date):
            raise ValidationError(f"{k} must be a date")
    if "booking_count" in vals:
        try:
            vals["booking_count"] = int(vals["booking_count"])
        except (TypeError, ValueError):
            raise ValidationError("booking_count must be a whole number") from None
        if vals["booking_count"] < 1:
            raise ValidationError("booking_count must be at least 1")
    if vals.get("weight_limit_kg") not in (None, ""):
        vals["weight_limit_kg"] = dec("weight_limit_kg", vals["weight_limit_kg"])
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        for step in ("invoice", "loading"):
            assert_step_editable(s, user.tenant_id, shipment_id, step)
        before = {k: _show(getattr(sh, k)) for k in vals}
        for k, v in vals.items():
            setattr(sh, k, v)
        if file_id is not None:
            sh.booking_file_id = file_id
        s.flush()
        audit.log(s, user.tenant_id, user.id, "shipment.apply_booking", "shipment", sh.id, before,
                  {k: _show(v) for k, v in vals.items()})
        return view_of(s, sh)


# ---- containers (Stage 5) -----------------------------------------------------------------------

def _clean_container(f: dict) -> dict:
    from services import iso6346
    no = iso6346.normalise(f.get("container_no", ""))
    if not iso6346.is_valid(no):
        raise ValidationError(f"{f.get('container_no', '')!r} is not a valid ISO 6346 container number")
    gross = dec("gross_kg", f.get("gross_kg"))
    net = dec("net_kg", f.get("net_kg"))
    if net > gross:
        raise ValidationError("Net weight cannot exceed gross weight")
    size = str(f.get("size") or "20").strip()
    if size not in ("20", "40"):
        raise ValidationError("Container size must be 20 or 40")
    return {"container_no": no, "seal_no": (f.get("seal_no") or "").strip(), "size": size,
            "gross_kg": gross, "net_kg": net, "lot_no": (f.get("lot_no") or "").strip()}


def _assert_container_edit(s: Session, user: CurrentUser, shipment_id: int) -> Shipment:
    sh = visible_shipment(s, user, shipment_id)
    for step in ("invoice", "loading"):
        assert_step_editable(s, user.tenant_id, shipment_id, step)
    return sh


def save_container(user: CurrentUser, shipment_id: int, container_id: int | None = None, **f) -> ShipmentView:
    """Add (container_id None) or edit a container. Weights are Decimal kg."""
    require_permission(user, "enter_data")
    v = _clean_container(f)
    with session_scope() as s:
        sh = _assert_container_edit(s, user, shipment_id)
        clash = s.scalar(select(ShipmentContainer.id).where(
            ShipmentContainer.tenant_id == user.tenant_id, ShipmentContainer.shipment_id == sh.id,
            ShipmentContainer.container_no == v["container_no"], ShipmentContainer.id != (container_id or 0)))
        if clash is not None:
            raise ValidationError(f"Container {v['container_no']} is already on this shipment")
        if container_id is None:
            c = ShipmentContainer(tenant_id=user.tenant_id, shipment_id=sh.id, **v)
            s.add(c)
            before, action_ = None, "container.add"
        else:
            c = s.scalar(select(ShipmentContainer).where(
                ShipmentContainer.tenant_id == user.tenant_id, ShipmentContainer.shipment_id == sh.id,
                ShipmentContainer.id == container_id))
            if c is None:
                raise LookupError("Container not found")
            before = {k: str(getattr(c, k)) for k in v}
            for k, val in v.items():
                setattr(c, k, val)
            action_ = "container.update"
        s.flush()
        audit.log(s, user.tenant_id, user.id, action_, "shipment_container", c.id, before,
                  {k: str(x) for k, x in v.items()})
        return view_of(s, sh)


def delete_container(user: CurrentUser, shipment_id: int, container_id: int) -> ShipmentView:
    require_permission(user, "enter_data")
    with session_scope() as s:
        sh = _assert_container_edit(s, user, shipment_id)
        c = s.scalar(select(ShipmentContainer).where(
            ShipmentContainer.tenant_id == user.tenant_id, ShipmentContainer.shipment_id == sh.id,
            ShipmentContainer.id == container_id))
        if c is None:
            raise LookupError("Container not found")
        before = {"container_no": c.container_no, "net_kg": str(c.net_kg)}
        from db.models import ContainerBag
        for b in s.scalars(select(ContainerBag).where(ContainerBag.tenant_id == user.tenant_id,
                                                      ContainerBag.container_id == c.id)).all():
            s.delete(b)
        s.delete(c)
        s.flush()
        audit.log(s, user.tenant_id, user.id, "container.delete", "shipment", sh.id,
                  {**before, "container_id": container_id}, None)
        return view_of(s, sh)


def set_bl_number(user: CurrentUser, shipment_id: int, bl_number: str) -> ShipmentView:
    """Stage 7 gate: Forms 6/9/COO need the B/L number."""
    require_permission(user, "enter_data")
    bl = (bl_number or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9/-]{4,39}", bl):
        raise ValidationError("B/L number must be 5-40 letters/digits")
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        assert_step_editable(s, user.tenant_id, shipment_id, "forms")
        before = sh.bl_number
        sh.bl_number = bl
        s.flush()
        audit.log(s, user.tenant_id, user.id, "shipment.set_bl", "shipment", sh.id, {"bl_number": before},
                  {"bl_number": bl})
        return view_of(s, sh)


# ---- package (bag) rows for the CTR (Stage 6) ---------------------------------------------------

def parse_bag_text(text: str) -> list[tuple[str, str]]:
    """One package per line: 'gross tare' separated by space, comma or tab. Blank lines are ignored."""
    rows = []
    for n, line in enumerate((text or "").splitlines(), 1):
        if not line.strip():
            continue
        parts = [p for p in re.split(r"[\s,;]+", line.strip()) if p]
        if len(parts) != 2:
            raise ValidationError(f"Line {n}: expected 'gross tare', got {line.strip()!r}")
        rows.append((parts[0], parts[1]))
    return rows


def save_bags(user: CurrentUser, shipment_id: int, container_id: int, rows: list[tuple]) -> ShipmentView:
    """Replace the package rows of one container. Net = gross - tare for every row (Decimal)."""
    from db.models import ContainerBag
    require_permission(user, "enter_data")
    clean = []
    for n, (g, t) in enumerate(rows, 1):
        g, t = dec(f"row {n} gross", g), dec(f"row {n} tare", t, allow_zero=True)
        if t >= g:
            raise ValidationError(f"Row {n}: tare {t} must be below gross {g}")
        clean.append((g, t, calc.bag_net(g, t)))
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        assert_step_editable(s, user.tenant_id, shipment_id, "loading")
        c = s.scalar(select(ShipmentContainer).where(
            ShipmentContainer.tenant_id == user.tenant_id, ShipmentContainer.shipment_id == sh.id,
            ShipmentContainer.id == container_id))
        if c is None:
            raise LookupError("Container not found")
        old = s.scalars(select(ContainerBag).where(ContainerBag.tenant_id == user.tenant_id,
                                                   ContainerBag.container_id == c.id)).all()
        for b in old:
            s.delete(b)
        s.flush()
        for i, (g, t, n_) in enumerate(clean, 1):
            s.add(ContainerBag(tenant_id=user.tenant_id, container_id=c.id, sn=i, gross_kg=g, tare_kg=t, net_kg=n_))
        s.flush()
        audit.log(s, user.tenant_id, user.id, "container.save_bags", "shipment_container", c.id,
                  {"rows": len(old)}, {"rows": len(clean), "net_total": str(sum((x[2] for x in clean), Decimal("0")))})
        return view_of(s, sh)


def get_bags(user: CurrentUser, shipment_id: int, container_id: int) -> list[dict]:
    from db.models import ContainerBag
    with session_scope() as s:
        sh = visible_shipment(s, user, shipment_id)
        rows = s.scalars(select(ContainerBag).where(
            ContainerBag.tenant_id == user.tenant_id, ContainerBag.container_id == container_id,
            ContainerBag.container_id.in_(select(ShipmentContainer.id).where(
                ShipmentContainer.tenant_id == user.tenant_id, ShipmentContainer.shipment_id == sh.id))
        ).order_by(ContainerBag.sn)).all()
        return [{"sn": b.sn, "gross_kg": b.gross_kg, "tare_kg": b.tare_kg, "net_kg": b.net_kg} for b in rows]
