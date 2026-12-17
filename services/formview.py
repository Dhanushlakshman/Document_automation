"""One document's "form": every field it prints, with the value known so far and where a missing one
comes from. Read only. The field list per document is config/fields.yaml."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from db.models import Commodity, Party, Tenant
from services import assistant, calc, documents, fields, snapshot
from services.auth import CurrentUser
from services.db import session_scope
from services.shipments import visible_shipment

DOC_NAMES = documents.DOC_NAMES
_PER_CONTAINER = ("container_no", "seal_no")
_TAB2 = ("vessel", "voyage", "etd", "port_of_loading", "port_of_discharge", "final_destination")


def tab_of(doc_type: str) -> int:
    """The Shipment page tab (1-4) that makes this document."""
    return documents.STEPS.index(documents.step_of(doc_type)) + 1


def _chat_data(user: CurrentUser, state: dict) -> dict:
    """What the chat knows before the shipment is saved."""
    v, boxes = state["values"], state["containers"]
    with session_scope() as s:
        data = snapshot.tenant_values(s.scalar(select(Tenant).where(Tenant.id == user.tenant_id)))
        if "buyer" in v:
            data.update(snapshot.buyer_values(s.scalar(select(Party).where(
                Party.tenant_id == user.tenant_id, Party.name == v["buyer"]))))
        if "commodity" in v:
            data.update(snapshot.commodity_values(s.scalar(select(Commodity).where(
                Commodity.tenant_id == user.tenant_id, Commodity.description == v["commodity"]))))
    for name in ("unit_price", "tolerance_pct", "incoterm", "advance_pct", "packing", "container_size"):
        if name in v:
            data[name] = v[name]
    data["currency"] = "USD"
    if "contract_date" in v:
        data["sc_date"] = v["contract_date"]
    if "quantity_mt" in v:
        data["contract_qty_kg"] = str(calc.mt_to_kg(v["quantity_mt"]))
    if "quantity_mt" in v and "unit_price" in v:
        value = calc.contract_value(calc.mt_to_kg(v["quantity_mt"]), Decimal(v["unit_price"]))
        data["contract_value"] = str(value)
        if "advance_pct" in v:
            data["advance_amount"] = str(calc.money(value * Decimal(v["advance_pct"]) / 100))
            data["payment_terms"] = assistant._payment_terms(v, value)
    if boxes:
        gross, net = calc.totals(boxes)
        size = v.get("container_size", "20")
        data.update(containers=boxes, container_count=len(boxes), total_gross_kg=str(gross),
                    total_net_kg=str(net), container_size_text=snapshot.container_size_text([size] * len(boxes)))
    return data


def _saved_data(user: CurrentUser, shipment_id: int) -> dict:
    with session_scope() as s:
        visible_shipment(s, user, shipment_id)
        data = snapshot.build_data(s, user.tenant_id, shipment_id,
                                   numbers=documents.numbers_for(s, user.tenant_id, shipment_id))
    data.pop("doc_date")                                   # shown from the document itself
    return data


def _missing(name: str, doc_type: str) -> str:
    source = fields.fields()[name]["source"]
    if source == "number":
        return "(given when a Manager confirms)"
    if name == "doc_date":
        return "(set when the document is made)"
    if name == "bl_number":
        return "(add on Shipment page, tab 4)"
    if name in _TAB2:
        return "(from the booking PDF, tab 2)"
    if name == "bags" or name.startswith("bag_"):
        return "(add on Shipment page, tab 3)"
    if name in _PER_CONTAINER or name in ("containers", "container_count", "container_size_text",
                                          "total_gross_kg", "total_net_kg", "invoice_value"):
        return "(after containers are added)"
    if fields.is_optional(name):
        return "(optional, empty)"
    return "(not answered yet)"


def _show(name: str, data: dict) -> str:
    boxes = data.get("containers") or []
    if name == "containers":
        value = ", ".join(c["container_no"] for c in boxes)
    elif name in _PER_CONTAINER:
        value = ", ".join(c[name] for c in boxes)
    elif name == "bags":
        value = sum(len(rows) for rows in data.get("_bags", {}).values())
    else:
        value = data.get(name)
        if name == "invoice_value" and not boxes:
            value = None
        if name in ("container_count", "total_gross_kg", "total_net_kg") and not boxes:
            value = None
    return "" if value in (None, "", 0) else str(value)


def form_rows(user: CurrentUser, doc_type: str, state: dict,
              shipment_id: int | None = None) -> list[tuple[str, str]]:
    """(label, value) of every field of one document. Uses the saved shipment if given, else the chat."""
    data = _saved_data(user, shipment_id) if shipment_id else _chat_data(user, state)
    if shipment_id:
        made = document_files(user, shipment_id, doc_type)
        if made and made[0].doc_date:
            data["doc_date"] = made[0].doc_date.isoformat()
    meta = fields.fields()
    return [(meta[n]["label"], _show(n, data) or _missing(n, doc_type)) for n in fields.fields_for(doc_type)]


def document_files(user: CurrentUser, shipment_id: int, doc_type: str) -> list[documents.DocView]:
    """The current files of one document type (CL and CTR have one per container)."""
    return [d for d in documents.list_documents(user, shipment_id, include_inactive=False)
            if d.doc_type == doc_type]
