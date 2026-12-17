from decimal import Decimal

from sqlalchemy import func, inspect, select

from db.models import (AppUser, Base, Commodity, NumberIssue, NumberSeries, Party, Shipment,
                       ShipmentContainer, Tenant)
from db.seed import DEMO_BL_NUMBER, TENANT_NAME, seed
from services import db as dbmod
from services.auth import verify_password


def iso6346_ok(number: str) -> bool:
    """Local check-digit helper for the fixture (the real rule is built in Stage 2)."""
    n = number.replace(" ", "").upper()
    values, v = {}, 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if v % 11 == 0:
            v += 1
        values[ch] = v
        v += 1
    total = sum((values[c] if c.isalpha() else int(c)) * 2 ** i for i, c in enumerate(n[:10]))
    return total % 11 % 10 == int(n[10])


def test_iso_helper_rejects_altered_digit():
    assert iso6346_ok("BMOU 2252750") and iso6346_ok("KIAU 5083438")
    assert not iso6346_ok("BMOU 2252751")


def test_tenant_loaded(session):
    t = session.scalar(select(Tenant))
    assert t.name == TENANT_NAME
    assert t.tenant_id == t.id
    assert t.defaults == {"basel_code": "B1010", "recovery_code": "R4"}
    # details printed on the client's SC / PI scans
    assert t.uen == "197701152N" and t.bank_details["swift"] == "UOVBSGSG"
    assert t.authorised_signatory == "Ching Kwee Shan"


def test_three_users_with_hashed_passwords(session):
    users = {u.role: u for u in session.scalars(select(AppUser))}
    assert set(users) == {"Clerk", "Manager", "Owner", "Tenant Admin"}
    for u in users.values():
        assert u.password_hash.startswith("$2")
        assert "demo" not in u.password_hash
    assert verify_password("manager-demo-123", users["Manager"].password_hash)


def test_demo_shipment_is_consistent(session):
    sh = session.scalar(select(Shipment))
    buyer = session.get(Party, sh.buyer_id)
    commodity = session.get(Commodity, sh.commodity_id)
    assert buyer.name == "EVERSHINE METALS" and buyer.iec == "BRJPA7659E"
    assert sh.reference == "2610-13" and sh.status == "Draft"
    assert commodity.hs_code == "72044900" and commodity.description == "REROLLABLE STEEL SCRAP"
    nos = [c.container_no for c in sh.containers]
    assert nos == ["BMOU2252750", "KIAU5083438"]
    assert all(iso6346_ok(n) for n in nos)
    total = sum(c.net_kg for c in sh.containers)
    assert total == Decimal("52220.000")
    assert total / 1000 == Decimal("52.220")
    assert all(isinstance(c.gross_kg, Decimal) for c in sh.containers)
    # contract: 54 MT +/-10% at USD 400 = USD 21,600 (the PI sample's value); actual load is within tolerance
    assert sh.quantity_kg == Decimal("54000.000") and sh.contract_value == Decimal("21600.00")
    assert abs(total - sh.quantity_kg) <= sh.quantity_kg * sh.tolerance_pct / 100
    assert sh.bl_number is None and DEMO_BL_NUMBER == "SWNSINKAT26005296"


def test_number_series_ready_but_nothing_issued(session):
    codes = {s.series_code: s for s in session.scalars(select(NumberSeries))}
    assert set(codes) == {"SC", "PI", "INV"}
    assert codes["PI"].linked_series == "SC"
    assert session.scalar(select(func.count()).select_from(NumberIssue)) == 0


def test_every_table_has_tenant_id_and_rows_carry_it(session):
    tid = session.scalar(select(Tenant.id))
    for table in Base.metadata.sorted_tables:
        assert "tenant_id" in table.c, f"{table.name} lacks tenant_id"
        bad = session.execute(select(func.count()).select_from(table)
                              .where(table.c.tenant_id.is_not(tid))).scalar()
        assert bad == 0, f"{table.name} has rows with wrong tenant_id"


def test_migration_matches_models(db_url):
    assert set(inspect(dbmod.get_engine()).get_table_names()) >= {t.name for t in Base.metadata.sorted_tables}


def test_seed_is_idempotent(session):
    before = {t.name: session.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}
    seed(session)
    seed(session)
    after = {t.name: session.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}
    assert before == after


def test_role_permissions_seeded_per_tenant(session):
    from db.models import RolePermission
    from services.auth import DEFAULT_PERMISSIONS
    rows = session.scalars(select(RolePermission)).all()
    got = {}
    for r in rows:
        got.setdefault(r.role, set()).add(r.permission)
    assert got == {k: set(v) for k, v in DEFAULT_PERMISSIONS.items()}
