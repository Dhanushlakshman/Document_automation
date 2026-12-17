"""Layer 1: each rule passes on the sample values and fails on a deliberately wrong one."""
import copy
from decimal import Decimal

import pytest

from services import calc, rules, snapshot
from helpers import CTR_SAMPLE_ROWS, golden_ctx


@pytest.fixture()
def ctx(session):
    return golden_ctx(session)


def result(ctx, rule_id):
    return rules.run_all(ctx, only={rule_id})[0]


def passes(ctx, rule_id):
    r = result(ctx, rule_id)
    assert r.ok, [f.message for f in r.findings]


def fails(ctx, rule_id, containing=""):
    r = result(ctx, rule_id)
    assert not r.ok, f"{rule_id} should have failed"
    assert any(containing in f.message for f in r.findings), [f.message for f in r.findings]
    return r


def test_golden_shipment_passes_every_rule(ctx):
    res = rules.run_all(ctx)
    assert len(res) == len(rules.REGISTRY) >= 17
    assert rules.failures(res) == []


# ---- money --------------------------------------------------------------------------------------

def test_contract_value(ctx):
    passes(ctx, "contract_value")
    assert ctx.data["contract_value"] == "21600.00"                 # 54 MT x USD 400
    ctx.docs["SC"]["contract_value"] = "39420.00"                   # the SC sample's figure vs 400/MT
    fails(ctx, "contract_value", "should be 21600.00")


def test_advance(ctx):
    passes(ctx, "advance")
    ctx.data["advance_amount"] = "30000.00"
    fails(ctx, "advance", "greater than the contract value")
    ctx.data["advance_amount"] = "10000.00"                         # 100% is stated, amount is not 100%
    fails(ctx, "advance", "does not match 100%")
    ctx.data["advance_pct"] = "150"
    fails(ctx, "advance", "between 0 and 100")


def test_invoice_value(ctx):
    passes(ctx, "invoice_value")
    assert ctx.docs["INV"]["invoice_value"] == "20888.00"           # 52.220 MT x USD 400
    ctx.docs["INV"]["invoice_value"] = "21600.00"                   # contract value used by mistake
    fails(ctx, "invoice_value", "should be 20888.00")


def test_tolerance(ctx):
    passes(ctx, "tolerance")
    ctx.data["contract_qty_kg"] = "40000"                           # 36.000 to 44.000 MT, actual 52.220
    fails(ctx, "tolerance", "outside")
    ctx.data["contract_qty_kg"] = "54000"
    ctx.data["total_net_kg"] = "59400.001"                          # just above 54 MT + 10%
    fails(ctx, "tolerance", "outside")


# ---- weights and containers ---------------------------------------------------------------------

def test_weight_totals(ctx):
    passes(ctx, "weight_totals")
    ctx.docs["PL"]["total_net_kg"] = "52221.000"
    fails(ctx, "weight_totals", "PL total net")


@pytest.mark.parametrize("doc", ["INV", "F6", "F9", "COO", "PSIC"])
def test_weight_totals_each_document(ctx, doc):
    ctx.docs[doc]["total_net_kg"] = "50000.000"
    fails(ctx, "weight_totals", f"{doc} total net")


def test_weight_totals_detects_stale_draft_after_a_container_edit(ctx):
    ctx.data["containers"][0]["net_kg"] = "26000.000"     # clerk edited the container after drafting
    ctx.data["total_net_kg"] = "51920.000"
    fails(ctx, "weight_totals", "out of date")


def test_gross_net(ctx):
    passes(ctx, "gross_net")
    ctx.data["containers"][0]["net_kg"] = "26301.000"     # net above gross 26300
    fails(ctx, "gross_net", "above gross")
    ctx.data["containers"][0]["net_kg"] = "26300.000"
    ctx.data["_bags"] = {"BMOU2252750": [{"sn": 1, "gross_kg": "10", "tare_kg": "2", "net_kg": "11"}]}
    fails(ctx, "gross_net", "package 1")


def test_container_count(ctx):
    ctx.data["_booking"] = {"count": 2, "size": "20"}
    passes(ctx, "container_count")
    ctx.data["_booking"] = {"count": 3, "size": "20"}
    fails(ctx, "container_count", "booking is for 3")
    ctx.data["_booking"] = {"count": 2, "size": "40"}
    fails(ctx, "container_count", "size is not 40")


def test_iso6346(ctx):
    passes(ctx, "iso6346")
    ctx.data["containers"][0]["container_no"] = "BMOU2252751"      # one digit altered
    fails(ctx, "iso6346", "BMOU2252751")
    ctx.data["containers"][0]["container_no"] = "BMO2252750"       # wrong format
    fails(ctx, "iso6346")


def test_duplicates(ctx):
    passes(ctx, "duplicates")
    ctx.data["containers"][1]["seal_no"] = ctx.data["containers"][0]["seal_no"].lower()
    fails(ctx, "duplicates", "Duplicate seal")
    ctx.data["containers"][1]["container_no"] = ctx.data["containers"][0]["container_no"]
    fails(ctx, "duplicates", "Duplicate container")


def test_seals(ctx):
    passes(ctx, "seals")
    ctx.data["containers"][1]["seal_no"] = " "
    fails(ctx, "seals", "KIAU5083438")


# ---- cross-document consistency -----------------------------------------------------------------

def test_party_consistency(ctx):
    passes(ctx, "party_consistency")
    ctx.docs["PL"]["buyer_iec"] = "BRJPA7659F"
    r = fails(ctx, "party_consistency", "buyer_iec")
    assert "PL" in r.findings[0].docs
    ctx.docs["PL"]["buyer_iec"] = ctx.docs["SC"]["buyer_iec"]
    ctx.docs["F6"]["buyer_gst"] = "33BRJPA7659E1ZV"
    fails(ctx, "party_consistency", "buyer_gst")


def test_party_consistency_ignores_case_and_spacing(ctx):
    ctx.docs["PL"]["buyer_name"] = "  Evershine   metals "
    passes(ctx, "party_consistency")


def test_commodity_consistency(ctx):
    passes(ctx, "commodity_consistency")
    ctx.docs["INV"]["commodity_description"] = "Silicon Sheets"
    fails(ctx, "commodity_consistency", "commodity_description")
    ctx.docs["INV"]["commodity_description"] = ctx.data["commodity_description"]
    ctx.docs["PL"]["hs_code"] = "72042190"
    fails(ctx, "commodity_consistency", "hs_code")


def test_commodity_hyphen_is_formatting_not_a_mismatch(ctx):
    # the client's own PL says RE-ROLLABLE, Forms 6/9 and the COO say REROLLABLE
    ctx.docs["PL"]["commodity_description"] = "RE-ROLLABLE STEEL SCRAP"
    passes(ctx, "commodity_consistency")


def test_voyage_consistency(ctx):
    passes(ctx, "voyage_consistency")
    ctx.docs["PL"]["vessel"] = "DING YUAN HUAN YU"
    fails(ctx, "voyage_consistency", "vessel")
    ctx.docs["PL"]["vessel"] = ctx.docs["INV"]["vessel"]
    ctx.docs["CL:BMOU2252750"]["port_of_discharge"] = "CHENNAI"
    fails(ctx, "voyage_consistency", "port_of_discharge")


def test_sc_pi_consistency_flags_the_three_known_sample_differences(ctx):
    passes(ctx, "sc_pi_consistency")
    # SC2026-113 vs PI2026-113 as printed in the client's samples
    ctx.docs["SC"].update(commodity_description="Silicon Sheets", unit_price="730.00", contract_value="39420.00")
    ctx.docs["PI"].update(commodity_description="MS STEEL SCRAPS", unit_price="400.00", contract_value="21600.00")
    r = fails(ctx, "sc_pi_consistency", "commodity_description")
    names = {f.fields[0] for f in r.findings}
    assert {"commodity_description", "unit_price", "contract_value"} <= names


# ---- completeness, dates, numbers, gates --------------------------------------------------------

def test_required_fields(ctx):
    passes(ctx, "required_fields")
    ctx.docs["PL"]["final_destination"] = ""
    fails(ctx, "required_fields", "Final destination")
    ctx.docs["PL"]["final_destination"] = "NA"                       # explicit NA is allowed
    passes(ctx, "required_fields")
    del ctx.docs["COO"]["origin_text"]
    fails(ctx, "required_fields", "Origin statement")


def test_required_fields_ignores_numbers_not_yet_issued(session):
    c = golden_ctx(session)
    c.docs["INV"]["invoice_number"] = ""                             # draft: "Number on confirm"
    passes(c, "required_fields")


def test_dates(ctx):
    passes(ctx, "dates")
    ctx.docs["PL"]["doc_date"] = "2026-10-01"                        # before the contract date 12 Oct
    fails(ctx, "dates", "before the contract date")
    ctx.docs["PL"]["doc_date"] = "2026-10-19"
    ctx.data["_booking"] = {"date": "2026-10-25"}
    ctx.data["etd"] = "2026-10-19"
    fails(ctx, "dates", "ETD")


def test_number_sequence(ctx):
    ctx.number_check = (112, 113)
    passes(ctx, "number_sequence")
    ctx.number_check = (112, 114)
    fails(ctx, "number_sequence", "last issued")


def test_bl_required(session):
    c = golden_ctx(session, with_bl=True)
    passes(c, "bl_required")
    c.data["bl_number"] = ""
    r = fails(c, "bl_required", "Bill of Lading")
    assert set(r.findings[0].docs) == {"F6", "F9", "COO"}
    c2 = golden_ctx(session, with_bl=False, doc_types=("SC", "PI", "INV", "PL"))
    passes(c2, "bl_required")                                       # not needed before the forms


def _ctr_ctx(session, rows=CTR_SAMPLE_ROWS, container="FCIU4922801"):
    c = golden_ctx(session, doc_types=("SC",))
    bags = [{"sn": i, "gross_kg": str(g), "tare_kg": str(t), "net_kg": str(g - t), "packing_type": "Bag"}
            for i, (g, t) in enumerate(rows, 1)]
    c.data["containers"] = [{"container_no": container, "seal_no": "YMAU939101", "size": "20",
                             "gross_kg": "12039", "net_kg": "12000", "lot_no": "1"}]
    c.data["_bags"] = {container: bags}
    c.data["packing"] = "Bags"
    c.docs = {f"CTR:{container}": snapshot.build_snapshot(c.data, "CTR", container)}
    return c


def test_ctr_arithmetic_on_the_aluminium_sample(session):
    c = _ctr_ctx(session)
    s = c.docs["CTR:FCIU4922801"]
    assert (s["bag_count"], s["bag_gross_total"], s["bag_tare_total"], s["bag_net_total"]) == (
        17, "12039", "39", "12000")                                 # the sample's printed totals
    passes(c, "ctr_arithmetic")
    passes(c, "iso6346")                                            # FCIU 4922801 is a valid number


def test_ctr_arithmetic_failures(session):
    c = _ctr_ctx(session)
    c.docs["CTR:FCIU4922801"]["bags"][0]["net_kg"] = "1043"         # 1046 - 2 is 1044
    fails(c, "ctr_arithmetic", "row 1")
    c = _ctr_ctx(session)
    c.docs["CTR:FCIU4922801"]["bag_count"] = 16
    fails(c, "ctr_arithmetic", "package count")
    c = _ctr_ctx(session, rows=CTR_SAMPLE_ROWS[:-1])                # one bag missing: 11,470 not 12,000
    fails(c, "ctr_arithmetic", "differs from the container's net")


def test_document_set(ctx):
    ctx.expect = frozenset({"CL"})
    passes(ctx, "document_set")
    del ctx.docs["CL:KIAU5083438"]
    fails(ctx, "document_set", "Missing CL for container KIAU5083438")
    ctx.expect = frozenset({"CL", "CTR"})
    ctx.data["packing"] = "Loose"                                    # loose cargo skips the CTR
    r = result(ctx, "document_set")
    assert not any("CTR" in f.message for f in r.findings)
    ctx.data["packing"] = "Bags"
    fails(ctx, "document_set", "Missing CTR")


def test_rules_use_decimal_not_float():
    assert calc.contract_value("54000", "400.00") == Decimal("21600.00")
    with pytest.raises(TypeError):
        calc.D(0.1)


def test_every_rule_has_a_dedicated_test():
    src = open(__file__, encoding="utf-8").read()
    for rule_id in rules.REGISTRY:
        assert f'"{rule_id}"' in src, f"no test mentions rule {rule_id}"
