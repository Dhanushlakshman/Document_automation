"""Builds the canonical shipment data and the per-document field snapshots.

Everything is JSON-safe (Decimals as strings, dates as ISO strings) so a snapshot can be frozen
in document.field_snapshot and compared by the rules without loss. Which fields a document carries
comes from config/fields.yaml (services.fields).
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Commodity, ContainerBag, Party, Shipment, ShipmentContainer, Tenant
from services import calc, fields


def _s(v):
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, date):
        return v.isoformat()
    return v


def tenant_values(t: Tenant) -> dict:
    bank = t.bank_details or {}
    dflt = t.defaults or {}
    return {
        "exporter_name": t.name, "exporter_address": t.address, "exporter_reg_no": t.uen,
        "exporter_phone": t.phone, "exporter_email": t.contact_email,
        "exporter_contact_person": t.contact_person, "exporter_contact_phone": t.contact_phone,
        "authorised_signatory": t.authorised_signatory,
        "bank_beneficiary": bank.get("beneficiary", ""), "bank_name": bank.get("bank", ""),
        "bank_address": bank.get("address", ""), "bank_account": bank.get("account", ""),
        "bank_swift": bank.get("swift", ""), "remarks_clause": t.remarks_clause,
        "basel_code_default": dflt.get("basel_code", ""), "recovery_code": dflt.get("recovery_code", ""),
    }


def buyer_values(buyer: Party) -> dict:
    return {
        "buyer_name": buyer.name, "buyer_address": buyer.address, "buyer_iec": buyer.iec,
        "buyer_gst": buyer.gst, "buyer_pan": buyer.pan, "buyer_contact_person": buyer.contact_person,
        "buyer_mobile": buyer.mobile, "buyer_email": buyer.email,
    }


def commodity_values(com: Commodity) -> dict:
    return {
        "commodity_description": com.description, "hs_code": com.hs_code, "itc_hs": com.itc_hs,
        "basel_no": com.basel_no, "scrap_type": com.scrap_type, "physical_form": com.physical_form,
        "origin_text": com.origin_text,
    }


def container_size_text(sizes: list[str]) -> str:
    c = Counter(sizes)
    return " + ".join(f"{n} X {sz}'" for sz, n in sorted(c.items()))


def build_data(session: Session, tenant_id: int, shipment_id: int, *,
               numbers: dict[str, str] | None = None, doc_date: date | None = None) -> dict:
    """Canonical values for every field of the dictionary, from the live rows (tenant-filtered)."""
    sh = session.scalar(select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.id == shipment_id))
    if sh is None:
        raise LookupError("Shipment not found for this tenant")
    t = session.scalar(select(Tenant).where(Tenant.id == tenant_id))
    buyer = session.scalar(select(Party).where(Party.tenant_id == tenant_id, Party.id == sh.buyer_id))
    com = session.scalar(select(Commodity).where(Commodity.tenant_id == tenant_id, Commodity.id == sh.commodity_id))
    conts = session.scalars(select(ShipmentContainer).where(
        ShipmentContainer.tenant_id == tenant_id, ShipmentContainer.shipment_id == shipment_id
    ).order_by(ShipmentContainer.id)).all()
    bags = {}
    for c in conts:
        rows = session.scalars(select(ContainerBag).where(
            ContainerBag.tenant_id == tenant_id, ContainerBag.container_id == c.id
        ).order_by(ContainerBag.sn)).all()
        bags[c.container_no] = [
            {"sn": r.sn, "gross_kg": _s(r.gross_kg), "tare_kg": _s(r.tare_kg), "net_kg": _s(r.net_kg),
             "packing_type": r.packing_type} for r in rows]

    containers = [{"container_no": c.container_no, "seal_no": c.seal_no, "size": c.size,
                   "gross_kg": _s(c.gross_kg), "net_kg": _s(c.net_kg), "lot_no": c.lot_no} for c in conts]
    tg, tn = calc.totals(containers)
    nums = numbers or {}
    cv = calc.contract_value(sh.quantity_kg, sh.unit_price)

    data = {
        **tenant_values(t), **buyer_values(buyer), **commodity_values(com),
        "contract_qty_kg": _s(sh.quantity_kg), "tolerance_pct": _s(sh.tolerance_pct),
        "unit_price": _s(sh.unit_price), "currency": sh.currency, "incoterm": sh.incoterm,
        "payment_terms": sh.payment_terms, "advance_amount": _s(sh.advance_amount) or "",
        "advance_pct": _s(sh.advance_pct) or "", "packing": sh.packing, "container_size": sh.container_size, "shipment_term": sh.shipment_term,
        "sc_date": _s(sh.sc_date) or "",
        "vessel": sh.vessel or "", "voyage": sh.voyage or "", "etd": _s(sh.etd) or "",
        "port_of_loading": sh.port_of_loading or "", "port_of_discharge": sh.port_of_discharge or "",
        "final_destination": sh.final_destination or "", "bl_number": sh.bl_number or "",
        "containers": containers,
        "contract_value": _s(cv), "invoice_value": _s(calc.invoice_value(tn, sh.unit_price)),
        "total_gross_kg": _s(tg), "total_net_kg": _s(tn), "container_count": len(containers),
        "container_size_text": container_size_text([c["size"] for c in containers]),
        "sc_number": nums.get("sc_number", ""), "pi_number": nums.get("pi_number", ""),
        "invoice_number": nums.get("invoice_number", ""),
        "doc_date": _s(doc_date or date.today()),
        # booking facts used by rules (not printed on any document)
        "_booking": {"count": sh.booking_count, "size": sh.booking_size, "date": _s(sh.booking_date),
                     "issue_date": _s(sh.booking_issue_date), "weight_limit_kg": _s(sh.weight_limit_kg)},
        "_bags": bags,
    }
    return data


def build_snapshot(data: dict, doc_type: str, sub_key: str = "") -> dict:
    """The frozen field set of one document. CL / CTR are per container (`sub_key` = container no.)."""
    snap = {f: data[f] for f in fields.fields_for(doc_type) if f in data}
    if doc_type == "PSIC":
        snap["containers"] = [{"container_no": c["container_no"], "seal_no": c["seal_no"],
                               "net_kg": c["net_kg"]} for c in data["containers"]]
    if doc_type in ("CL", "CTR"):
        c = next((x for x in data["containers"] if x["container_no"] == sub_key), None)
        if c is None:
            raise LookupError(f"No container {sub_key!r} in this shipment")
        snap["container_no"], snap["seal_no"] = c["container_no"], c["seal_no"]
    if doc_type == "CTR":
        rows = data["_bags"].get(sub_key, [])
        snap["bags"] = rows
        snap["bag_count"] = len(rows)
        g, n = calc.totals(rows)
        t = sum((calc.D(r["tare_kg"]) for r in rows), Decimal("0"))
        snap["bag_gross_total"], snap["bag_tare_total"], snap["bag_net_total"] = _s(g), _s(t), _s(n)
    return snap


def doc_key(doc_type: str, sub_key: str = "") -> str:
    return f"{doc_type}:{sub_key}" if sub_key else doc_type
