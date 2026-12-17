"""Read-side queries used by pages. Every query filters on tenant_id and respects the fetch rule."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from db.models import Tenant
from services import shipments
from services.auth import CurrentUser
from services.db import session_scope
from sqlalchemy import select


@dataclass(frozen=True)
class ShipmentSummary:
    id: int
    reference: str
    buyer: str
    status: str
    containers: tuple[str, ...]
    total_kg: Decimal
    value: Decimal
    currency: str
    commodity: str
    bl_number: str
    next_step: str


NEXT_STEP = {"Draft": "Make and confirm the Sales Contract", "Contract": "Make the Invoice and Packing List",
             "Loading": "Make the loading documents", "Awaiting B/L": "Enter the B/L number, make the Forms",
             "Complete": "Done: download the shipment pack"}


@dataclass(frozen=True)
class Overview:
    tenant_name: str
    shipments: tuple[ShipmentSummary, ...]


def overview(user: CurrentUser) -> Overview:
    with session_scope() as s:
        tenant = s.scalar(select(Tenant).where(Tenant.id == user.tenant_id))
    rows = shipments.list_views(user)
    return Overview(tenant.name if tenant else "", tuple(
        ShipmentSummary(v.id, v.reference, v.buyer_name, v.status, tuple(c.container_no for c in v.containers),
                        v.total_net_kg, v.contract_value, v.currency, v.commodity, v.bl_number,
                        NEXT_STEP.get(v.status, "")) for v in rows))
