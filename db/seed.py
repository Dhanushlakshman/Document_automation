"""Seed: First Recycling Industries Pte Ltd, four users, one consistent demo shipment.

Values come from the client's samples/: the Evershine chain (Packing List, Customs Letter,
Form 6, Form 9, Certificate of Origin) plus the tenant details printed on the Sales Contract
and Proforma Invoice (registration no., phone, bank details, remarks clause). Where a value is
NOT in those files it is marked ASSUMPTION and listed in the report to the user.

Run directly:  python -m db.seed      (idempotent)
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import (
    AppUser, Commodity, NumberSeries, Party, RolePermission, Shipment, ShipmentContainer, Tenant,
)
from services.auth import DEFAULT_PERMISSIONS, hash_password

TENANT_NAME = "First Recycling Industries Pte Ltd"

DEMO_USERS = [
    # (role, full_name, email, password)  fake demo credentials, seeded data only
    ("Clerk", "Demo Clerk", "clerk@firstrecycling.example", "clerk-demo-123"),
    ("Manager", "Demo Manager", "manager@firstrecycling.example", "manager-demo-123"),
    ("Owner", "Demo Owner", "owner@firstrecycling.example", "owner-demo-123"),
    ("Tenant Admin", "Demo Admin", "admin@firstrecycling.example", "admin-demo-123"),
]

# The Bill of Lading appears on Form 6 row 6 and the COO. It is deliberately NOT stored on the
# seeded shipment: the shipment sits before Phase C so the B/L gate can be proven.
DEMO_BL_NUMBER = "SWNSINKAT26005296"
DEMO_DOC_DATE = date(2026, 10, 19)  # date printed on the Evershine PL, Customs Letter, forms, COO

SC_REMARKS = (
    "This Contract must be signed and returned to us by fax or email within 2 working days "
    "from the above contractual date. Otherwise, the contract will be deemed null, and void, "
    "seller has the right to terminate this contract. No claims or whatsoever can be made by "
    "buyer against the seller."
)

BANK = {
    "beneficiary": "FIRST RECYCLING INDUSTRIES PTE LTD",
    "bank": "UNITED OVERSEAS BANK LTD. \u2013 MAIN BRANCH",
    "address": "80 RAFFLES PLACE, UOB PLAZA 1, SINGAPORE 048624.",
    "account": "401-900-594-6 (USD)",
    "swift": "UOVBSGSG",
}

BUYER = dict(
    name="EVERSHINE METALS",
    # three lines and an en dash exactly as the client's Packing List and Form 6 print it
    address="No. D-31, Sathangadu Iron and Steel Market\n"
            "Manali Express Road, Chennai \u2013 600068.\n"
            "Tamil Nadu, India.",
    country="India",
    iec="BRJPA7659E",
    gst="33BRJPA7659E1ZU",
    pan="BRJPA7659E",
    contact_person="Mr Ankit",
    mobile="+91 93630 56145",
    email="evershinemetals@hotmail.com",
)

CONTAINERS = [
    # container_no (canonical, no space; documents show BMOU 2252750), seal, size, gross_kg, net_kg, lot
    ("BMOU2252750", "SWEN 09052", "20", Decimal("26300.000"), Decimal("26300.000"), "1"),
    ("KIAU5083438", "SWEN 09053", "20", Decimal("25920.000"), Decimal("25920.000"), "1"),
]


def seed(session: Session) -> Tenant:
    """Load demo data. If the tenant already exists nothing is changed."""
    existing = session.scalar(select(Tenant).where(Tenant.name == TENANT_NAME))
    if existing is not None:
        return existing

    tenant = Tenant(
        name=TENANT_NAME,
        address="15 Tuas South Street 5, Singapore 637570",
        uen="197701152N",
        phone="(65) 6861 4225",
        contact_email="ops@firstrecycling.com.sg",
        contact_person="Shan Shan",
        contact_phone="+65 9797 7347",
        authorised_signatory="Ching Kwee Shan",
        remarks_clause=SC_REMARKS,
        bank_details=BANK,
        defaults={"basel_code": "B1010", "recovery_code": "R4"},
    )
    session.add(tenant)
    session.flush()
    tid = tenant.id

    users = {}
    for role, name, email, pw in DEMO_USERS:
        u = AppUser(tenant_id=tid, email=email, full_name=name, role=role,
                    password_hash=hash_password(pw))
        session.add(u)
        users[role] = u

    for role, perms in DEFAULT_PERMISSIONS.items():
        for perm in sorted(perms):
            session.add(RolePermission(tenant_id=tid, role=role, permission=perm))

    buyer = Party(tenant_id=tid, **BUYER)
    commodity = Commodity(
        tenant_id=tid,
        # Forms 6/9 and the COO say REROLLABLE, the Packing List says RE-ROLLABLE: the client's own
        # files disagree. We store the regulatory spelling once (client question).
        description="REROLLABLE STEEL SCRAP",
        hs_code="72044900",  # stored once as 8 digits; formatted per document (7204-4900 on the PL)
        itc_hs="7204",
        basel_no="B1010",
        origin_text="STOCK LOT ARE OF SINGAPORE ORIGIN",
        scrap_type="Unshredded",  # ASSUMPTION: not stated for the Evershine chain
        physical_form="Solid",
    )
    session.add_all([buyer, commodity])
    session.flush()

    unit_price = Decimal("400.00")  # ASSUMPTION: USD per MT; matches the PI sample, not the Evershine chain
    contract_kg = Decimal("54000.000")  # ASSUMPTION: contract quantity 54 MT +/- 10% (as on the SC/PI samples)
    contract_value = (contract_kg / Decimal("1000") * unit_price).quantize(Decimal("0.01"))
    shipment = Shipment(
        tenant_id=tid,
        reference="2610-13",
        buyer_id=buyer.id,
        consignee_id=buyer.id,
        commodity_id=commodity.id,
        quantity_kg=contract_kg,
        unit_price=unit_price,
        currency="USD",
        contract_value=contract_value,  # 21,600.00 as on the PI sample
        tolerance_pct=Decimal("10"),
        sc_date=date(2026, 10, 12),  # ASSUMPTION: the Evershine chain has no SC
        incoterm="EX-YARD",
        payment_terms=("Buyer shall pay 100% payment (Being USD 21,600.00) of the total contract "
                       "value before Loading/shipment."),
        advance_pct=Decimal("100"),
        advance_amount=Decimal("21600.00"),
        packing="Loose",
        shipment_term="Prompt Shipment",
        vessel="XIN HANG ZHOU",
        voyage="V.219W",
        etd=DEMO_DOC_DATE,
        port_of_loading="SINGAPORE",
        port_of_discharge="KATTUPALLI PORT, INDIA",
        final_destination="KATTUPALLI PORT, INDIA",
        booking_count=2,
        booking_size="20",
        bl_number=None,
        status="Draft",
        created_by=users["Clerk"].id,
    )
    session.add(shipment)
    session.flush()

    for no, seal, size, gross, net, lot in CONTAINERS:
        session.add(ShipmentContainer(
            tenant_id=tid, shipment_id=shipment.id, container_no=no, seal_no=seal,
            size=size, gross_kg=gross, net_kg=net, lot_no=lot,
        ))

    # Number series. Nothing is issued here: the Confirm transaction owns issuing.
    # ASSUMPTIONS: SC/PI next = 113 (sample SC2026-113); INV next = 2610-13, monthly reset
    # (client question 3 is still open).
    session.add_all([
        NumberSeries(tenant_id=tid, series_code="SC", pattern="{PREFIX}{YYYY}-{SEQ:3}", current_value=112),
        NumberSeries(tenant_id=tid, series_code="PI", pattern="{PREFIX}{YYYY}-{SEQ:3}", current_value=112,
                     linked_series="SC"),
        NumberSeries(tenant_id=tid, series_code="INV", pattern="{YY}{MM}-{SEQ:2}", current_value=12,
                     reset_rule="monthly", period_key="2610"),
    ])
    session.flush()
    session.flush()
    from services import search
    search.reindex_all(session)
    return tenant


def main() -> None:
    from services.db import session_scope, upgrade_to_head

    upgrade_to_head()
    with session_scope() as s:
        t = seed(s)
        print(f"Seeded tenant '{t.name}' (id={t.id})")


if __name__ == "__main__":
    main()
