"""Master data (buyers, products). Read access for every signed-in role; edits need edit_masters."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_, select

from db.models import Commodity, Party, Shipment
from services import audit
from services.auth import CurrentUser, require_permission
from services.db import session_scope


@dataclass(frozen=True)
class BuyerView:
    id: int
    name: str
    address: str
    iec: str
    gst: str
    pan: str
    contact_person: str
    mobile: str
    email: str
    country: str


@dataclass(frozen=True)
class CommodityView:
    id: int
    description: str
    hs_code: str
    itc_hs: str
    basel_no: str
    scrap_type: str
    origin_text: str


def list_buyers(user: CurrentUser) -> list[BuyerView]:
    with session_scope() as s:
        rows = s.scalars(select(Party).where(Party.tenant_id == user.tenant_id).order_by(Party.name)).all()
        return [BuyerView(r.id, r.name, r.address, r.iec, r.gst, r.pan, r.contact_person, r.mobile, r.email, r.country or "")
                for r in rows]


def list_commodities(user: CurrentUser) -> list[CommodityView]:
    with session_scope() as s:
        rows = s.scalars(select(Commodity).where(Commodity.tenant_id == user.tenant_id)
                         .order_by(Commodity.description)).all()
        return [CommodityView(r.id, r.description, r.hs_code, r.itc_hs, r.basel_no, r.scrap_type, r.origin_text)
                for r in rows]


def _clean(fields: dict) -> dict:
    """Pasted values often carry tabs or spaces around them."""
    return {k: v.strip() if isinstance(v, str) else v for k, v in fields.items()}


def _refuse_duplicate(s, model, column, tenant_id: int, name: str, own_id: int | None) -> None:
    rows = s.execute(select(model.id, column).where(model.tenant_id == tenant_id)).all()
    if any(i != own_id and (n or "").strip().casefold() == name.casefold() for i, n in rows):
        raise ValueError(f"'{name}' already exists. Use the saved one or choose another name.")


def save_buyer(user: CurrentUser, *, buyer_id: int | None = None, **fields) -> int:
    require_permission(user, "edit_masters")
    allowed = {"name", "address", "country", "iec", "gst", "pan", "contact_person", "mobile", "email"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"Unknown buyer fields: {sorted(bad)}")
    fields = _clean(fields)
    if not (fields.get("name") or "").strip() and buyer_id is None:
        raise ValueError("Buyer name is required")
    with session_scope() as s:
        if fields.get("name"):
            _refuse_duplicate(s, Party, Party.name, user.tenant_id, fields["name"], buyer_id)
        if buyer_id is None:
            row = Party(tenant_id=user.tenant_id, **fields)
            s.add(row)
            s.flush()
            audit.log(s, user.tenant_id, user.id, "master.buyer.create", "party", row.id, None, dict(fields))
        else:
            row = s.scalar(select(Party).where(Party.tenant_id == user.tenant_id, Party.id == buyer_id))
            if row is None:
                raise LookupError("Buyer not found")
            before = {k: getattr(row, k) for k in fields}
            for k, v in fields.items():
                setattr(row, k, v)
            s.flush()
            audit.log(s, user.tenant_id, user.id, "master.buyer.update", "party", row.id, before, dict(fields))
        return row.id


def save_commodity(user: CurrentUser, *, commodity_id: int | None = None, **fields) -> int:
    require_permission(user, "edit_masters")
    allowed = {"description", "hs_code", "itc_hs", "basel_no", "origin_text", "scrap_type", "physical_form"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"Unknown commodity fields: {sorted(bad)}")
    fields = _clean(fields)
    if commodity_id is None and not fields.get("description"):
        raise ValueError("Commodity description is required")
    if "hs_code" in fields:
        hs = str(fields["hs_code"]).replace("-", "").replace(".", "").strip()
        if not (hs.isdigit() and len(hs) == 8):
            raise ValueError("HS code must be 8 digits")
        fields["hs_code"] = hs
    with session_scope() as s:
        if fields.get("description"):
            _refuse_duplicate(s, Commodity, Commodity.description, user.tenant_id, fields["description"],
                              commodity_id)
        if commodity_id is None:
            row = Commodity(tenant_id=user.tenant_id, **fields)
            s.add(row)
            s.flush()
            audit.log(s, user.tenant_id, user.id, "master.commodity.create", "commodity", row.id, None, dict(fields))
        else:
            row = s.scalar(select(Commodity).where(Commodity.tenant_id == user.tenant_id,
                                                   Commodity.id == commodity_id))
            if row is None:
                raise LookupError("Commodity not found")
            before = {k: getattr(row, k) for k in fields}
            for k, v in fields.items():
                setattr(row, k, v)
            s.flush()
            audit.log(s, user.tenant_id, user.id, "master.commodity.update", "commodity", row.id, before, dict(fields))
        return row.id


def _delete(user: CurrentUser, model, record_id: int, uses, label: str, kind: str) -> None:
    require_permission(user, "edit_masters")
    with session_scope() as s:
        row = s.scalar(select(model).where(model.tenant_id == user.tenant_id, model.id == record_id))
        if row is None:
            raise LookupError(f"{label} not found")
        if s.scalar(select(Shipment.id).where(Shipment.tenant_id == user.tenant_id, uses).limit(1)):
            raise ValueError(f"This {label.lower()} is used by a shipment, so it cannot be deleted. You can edit it.")
        name = getattr(row, "name", None) or getattr(row, "description", "")
        s.delete(row)
        audit.log(s, user.tenant_id, user.id, f"master.{kind}.delete", kind, record_id, {"name": name}, None)


def delete_buyer(user: CurrentUser, buyer_id: int) -> None:
    _delete(user, Party, buyer_id, or_(Shipment.buyer_id == buyer_id, Shipment.consignee_id == buyer_id),
            "Buyer", "buyer")


def delete_commodity(user: CurrentUser, commodity_id: int) -> None:
    _delete(user, Commodity, commodity_id, Shipment.commodity_id == commodity_id, "Commodity", "commodity")
