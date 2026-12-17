"""SQLAlchemy models for every table in ARCHITECTURE.md section 5.

Every table carries tenant_id. Weights and money are Decimal (stored as text so
SQLite never rounds them through a float).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer,
    String, Text, UniqueConstraint, event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

ROLES = ("Clerk", "Manager", "Owner", "Tenant Admin")
DOC_STATUSES = ("Draft", "Checked", "Confirmed", "Superseded", "Void")
SHIPMENT_STATUSES = ("Draft", "Contract", "Loading", "Awaiting B/L", "Complete")


class DecimalText(TypeDecorator):
    """Exact Decimal stored as text (SQLite has no true decimal type)."""
    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, float):
            raise TypeError("Use Decimal, not float, for weights and money")
        return str(Decimal(value))

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(value)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


def tenant_fk() -> Mapped[int]:
    return mapped_column(ForeignKey("tenant.id"), nullable=False, index=True)


class Tenant(Base):
    __tablename__ = "tenant"
    id: Mapped[int] = mapped_column(primary_key=True)
    # tenant_id equals id; filled by the after_insert hook below.
    tenant_id: Mapped[int | None] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    address: Mapped[str] = mapped_column(Text, default="")
    uen: Mapped[str] = mapped_column(String(40), default="")
    letterhead_key: Mapped[str | None] = mapped_column(String(300))
    bank_details: Mapped[dict] = mapped_column(JSON, default=dict)
    contact_person: Mapped[str] = mapped_column(String(120), default="")
    contact_email: Mapped[str] = mapped_column(String(200), default="")
    contact_phone: Mapped[str] = mapped_column(String(60), default="")
    defaults: Mapped[dict] = mapped_column(JSON, default=dict)  # basel B1010, recovery R4
    phone: Mapped[str] = mapped_column(String(60), default="")
    authorised_signatory: Mapped[str] = mapped_column(String(120), default="")
    remarks_clause: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


@event.listens_for(Tenant, "after_insert")
def _tenant_self_id(mapper, connection, target):
    connection.execute(
        Tenant.__table__.update().where(Tenant.id == target.id).values(tenant_id=target.id)
    )
    target.tenant_id = target.id


class AppUser(Base):
    __tablename__ = "app_user"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_user_tenant_email"),
        CheckConstraint("role IN ('Clerk','Manager','Owner','Tenant Admin')", name="ck_user_role"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    email: Mapped[str] = mapped_column(String(200))
    full_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class RolePermission(Base):
    """Per-tenant permission matrix (PRD section 2): the Tenant Admin can change it."""
    __tablename__ = "role_permission"
    __table_args__ = (UniqueConstraint("tenant_id", "role", "permission", name="uq_role_permission"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    role: Mapped[str] = mapped_column(String(20))
    permission: Mapped[str] = mapped_column(String(30))


class Party(Base):
    __tablename__ = "party"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_party_tenant_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(Text, default="")
    country: Mapped[str] = mapped_column(String(80), default="")
    iec: Mapped[str] = mapped_column(String(40), default="")
    gst: Mapped[str] = mapped_column(String(40), default="")
    pan: Mapped[str] = mapped_column(String(40), default="")
    contact: Mapped[str] = mapped_column(String(200), default="")  # free-text notes
    contact_person: Mapped[str] = mapped_column(String(120), default="")
    mobile: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(200), default="")


class Commodity(Base):
    __tablename__ = "commodity"
    __table_args__ = (
        CheckConstraint("length(hs_code) = 8", name="ck_commodity_hs8"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    description: Mapped[str] = mapped_column(String(300))
    hs_code: Mapped[str] = mapped_column(String(8))  # 8 digits, formatted per document
    itc_hs: Mapped[str] = mapped_column(String(20), default="")
    basel_no: Mapped[str] = mapped_column(String(20), default="")
    origin_text: Mapped[str] = mapped_column(String(200), default="")
    scrap_type: Mapped[str] = mapped_column(String(20), default="Unshredded")
    physical_form: Mapped[str] = mapped_column(String(40), default="Solid")


class Shipment(Base):
    __tablename__ = "shipment"
    __table_args__ = (
        CheckConstraint(
            "status IN ('Draft','Contract','Loading','Awaiting B/L','Complete')",
            name="ck_shipment_status",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    reference: Mapped[str] = mapped_column(String(60))  # human label, e.g. invoice 2610-13
    buyer_id: Mapped[int] = mapped_column(ForeignKey("party.id"))
    consignee_id: Mapped[int | None] = mapped_column(ForeignKey("party.id"))
    commodity_id: Mapped[int] = mapped_column(ForeignKey("commodity.id"))
    quantity_kg: Mapped[Decimal] = mapped_column(DecimalText)
    unit_price: Mapped[Decimal] = mapped_column(DecimalText)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    contract_value: Mapped[Decimal] = mapped_column(DecimalText)
    tolerance_pct: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("10"))
    # Sales contract terms (quantity_kg above is the CONTRACT quantity)
    sc_date: Mapped[date | None] = mapped_column(Date)
    incoterm: Mapped[str] = mapped_column(String(30), default="EX-YARD")
    payment_terms: Mapped[str] = mapped_column(Text, default="")
    advance_amount: Mapped[Decimal | None] = mapped_column(DecimalText)
    advance_pct: Mapped[Decimal | None] = mapped_column(DecimalText)
    packing: Mapped[str] = mapped_column(String(20), default="Loose")  # Loose | Bags
    container_size: Mapped[str] = mapped_column(String(10), default="20")  # contract: loaded in 20' containers
    shipment_term: Mapped[str] = mapped_column(String(60), default="Prompt Shipment")
    # Booking (input from the shipping line)
    job_no: Mapped[str | None] = mapped_column(String(60))
    carrier_ref: Mapped[str | None] = mapped_column(String(60))
    booking_issue_date: Mapped[date | None] = mapped_column(Date)
    booking_date: Mapped[date | None] = mapped_column(Date)
    eta: Mapped[date | None] = mapped_column(Date)
    cut_off: Mapped[date | None] = mapped_column(Date)
    final_destination: Mapped[str | None] = mapped_column(String(120))
    booking_count: Mapped[int | None] = mapped_column(Integer)
    booking_size: Mapped[str | None] = mapped_column(String(10))
    weight_limit_kg: Mapped[Decimal | None] = mapped_column(DecimalText)  # per container, from booking
    booking_file_id: Mapped[int | None] = mapped_column(ForeignKey("file_object.id"))
    booking_ref: Mapped[str | None] = mapped_column(String(60))
    vessel: Mapped[str | None] = mapped_column(String(120))
    voyage: Mapped[str | None] = mapped_column(String(60))
    etd: Mapped[date | None] = mapped_column(Date)
    port_of_loading: Mapped[str | None] = mapped_column(String(120))
    port_of_discharge: Mapped[str | None] = mapped_column(String(120))
    bl_number: Mapped[str | None] = mapped_column(String(60))  # Phase C gate
    status: Mapped[str] = mapped_column(String(20), default="Draft")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    containers: Mapped[list["ShipmentContainer"]] = relationship(
        back_populates="shipment", order_by="ShipmentContainer.id"
    )


class ShipmentContainer(Base):
    __tablename__ = "shipment_container"
    __table_args__ = (
        UniqueConstraint("tenant_id", "shipment_id", "container_no", name="uq_container_shipment_no"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipment.id"), index=True)
    container_no: Mapped[str] = mapped_column(String(11))
    seal_no: Mapped[str] = mapped_column(String(40), default="")
    size: Mapped[str] = mapped_column(String(10), default="20")
    gross_kg: Mapped[Decimal] = mapped_column(DecimalText)
    net_kg: Mapped[Decimal] = mapped_column(DecimalText)
    lot_no: Mapped[str] = mapped_column(String(40), default="")

    shipment: Mapped[Shipment] = relationship(back_populates="containers")
    bags: Mapped[list["ContainerBag"]] = relationship(order_by="ContainerBag.sn")


class ContainerBag(Base):
    __tablename__ = "container_bag"
    __table_args__ = (UniqueConstraint("tenant_id", "container_id", "sn", name="uq_bag_container_sn"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    container_id: Mapped[int] = mapped_column(ForeignKey("shipment_container.id"), index=True)
    sn: Mapped[int] = mapped_column(Integer)
    gross_kg: Mapped[Decimal] = mapped_column(DecimalText)
    tare_kg: Mapped[Decimal] = mapped_column(DecimalText)
    net_kg: Mapped[Decimal] = mapped_column(DecimalText)
    packing_type: Mapped[str] = mapped_column(String(40), default="Bag")


class ChatSession(Base):
    """One saved assistant chat: what was said and the answers collected so far."""
    __tablename__ = "chat_session"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    user_id: Mapped[int] = mapped_column(ForeignKey("app_user.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    state: Mapped[dict] = mapped_column(JSON)
    log: Mapped[list] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class FileObject(Base):
    __tablename__ = "file_object"
    __table_args__ = (
        CheckConstraint("kind IN ('generated','upload')", name="ck_file_kind"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    storage_key: Mapped[str] = mapped_column(String(300))
    filename: Mapped[str] = mapped_column(String(200), default="")
    sha256: Mapped[str] = mapped_column(String(64), default="")
    kind: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TemplateVersion(Base):
    __tablename__ = "template_version"
    __table_args__ = (
        UniqueConstraint("tenant_id", "doc_type", "version", name="uq_template_version"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    doc_type: Mapped[str] = mapped_column(String(20))
    file_id: Mapped[int | None] = mapped_column(ForeignKey("file_object.id"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Document(Base):
    __tablename__ = "document"
    __table_args__ = (
        UniqueConstraint("tenant_id", "shipment_id", "doc_type", "sub_key", "revision", name="uq_document_revision"),
        CheckConstraint("status IN ('Draft','Checked','Confirmed','Superseded','Void')", name="ck_document_status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipment.id"), index=True)
    doc_type: Mapped[str] = mapped_column(String(20))  # SC, PI, INV, PL, CL, CTR, PSIC, F6, F9, COO
    sub_key: Mapped[str] = mapped_column(String(30), default="")  # container no. for CL / CTR
    doc_date: Mapped[date | None] = mapped_column(Date)
    number: Mapped[str | None] = mapped_column(String(40))
    revision: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="Draft")
    field_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    template_version_id: Mapped[int | None] = mapped_column(ForeignKey("template_version.id"))
    file_id: Mapped[int | None] = mapped_column(ForeignKey("file_object.id"))
    pdf_file_id: Mapped[int | None] = mapped_column(ForeignKey("file_object.id"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NumberSeries(Base):
    __tablename__ = "number_series"
    __table_args__ = (UniqueConstraint("tenant_id", "series_code", name="uq_series_tenant_code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    series_code: Mapped[str] = mapped_column(String(10))  # SC, PI, INV
    pattern: Mapped[str] = mapped_column(String(60))
    current_value: Mapped[int] = mapped_column(Integer, default=0)
    reset_rule: Mapped[str] = mapped_column(String(20), default="never")  # never|monthly|yearly
    linked_series: Mapped[str | None] = mapped_column(String(10))  # PI shares SC sequence
    period_key: Mapped[str | None] = mapped_column(String(10))  # e.g. '2610' (monthly) or '2026' (yearly)


class NumberIssue(Base):
    """One row per number issued. Never deleted (Stage 1 writes these)."""
    __tablename__ = "number_issue"
    __table_args__ = (UniqueConstraint("tenant_id", "series", "number", name="uq_number_issue"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    series: Mapped[str] = mapped_column(String(10))
    number: Mapped[str] = mapped_column(String(40))
    seq: Mapped[int] = mapped_column(Integer)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("document.id"))
    issued_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AiNote(Base):
    __tablename__ = "ai_note"
    __table_args__ = (
        CheckConstraint("status IN ('open','accepted','dismissed')", name="ck_ai_note_status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"), index=True)
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="open")
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = tenant_fk()
    user_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    action: Mapped[str] = mapped_column(String(60))
    entity: Mapped[str] = mapped_column(String(40), default="")
    entity_id: Mapped[int | None] = mapped_column(Integer)
    before: Mapped[dict | None] = mapped_column(JSON)
    after: Mapped[dict | None] = mapped_column(JSON)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


Index("ix_audit_tenant_at", AuditLog.tenant_id, AuditLog.at)
