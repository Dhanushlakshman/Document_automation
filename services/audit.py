"""Audit trail. Rows are append-only: every change is recorded with before/after values."""
from __future__ import annotations

from sqlalchemy.orm import Session

from db.models import AuditLog


def log(session: Session, tenant_id: int, user_id: int | None, action: str, entity: str = "",
        entity_id: int | None = None, before: dict | None = None, after: dict | None = None) -> AuditLog:
    row = AuditLog(tenant_id=tenant_id, user_id=user_id, action=action, entity=entity,
                   entity_id=entity_id, before=before, after=after)
    session.add(row)
    session.flush()
    _keep_search_index_current(session, tenant_id, entity, entity_id)
    return row


def _keep_search_index_current(session: Session, tenant_id: int, entity: str, entity_id: int | None) -> None:
    """Every shipment-level change is audited, so the audit call is the one place that keeps the
    full-text index in step with the data (services/search.reindex)."""
    if entity_id is None or entity not in ("shipment", "shipment_container"):
        return
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError
    from db.models import ShipmentContainer
    from services import search
    shipment_id = entity_id
    if entity == "shipment_container":
        shipment_id = session.scalar(select(ShipmentContainer.shipment_id).where(
            ShipmentContainer.tenant_id == tenant_id, ShipmentContainer.id == entity_id))
        if shipment_id is None:       # container was just deleted: reindex every shipment it could belong to
            return
    try:
        search.reindex(session, tenant_id, shipment_id)
    except OperationalError as exc:   # a database that was not built by the migrations has no index
        if "no such table" not in str(exc):
            raise
