from datetime import date
from decimal import Decimal

import pytest

from services import calc, fields, iso6346

SAMPLE_CONTAINERS = ["BMOU 2252750", "KIAU 5083438", "FCIU 4922801", "INLU 2200413", "UETU 2008810",
                     "BSVU 2206991"]


@pytest.mark.parametrize("no", SAMPLE_CONTAINERS)
def test_all_six_sample_container_numbers_pass_iso6346(no):
    assert iso6346.is_valid(no)


@pytest.mark.parametrize("no", SAMPLE_CONTAINERS)
def test_altering_one_digit_fails_iso6346(no):
    n = iso6346.normalise(no)
    bad = n[:-1] + str((int(n[-1]) + 1) % 10)
    assert not iso6346.is_valid(bad)


def test_iso6346_format_and_display():
    assert not iso6346.is_valid("BMOU22527") and not iso6346.is_valid("")
    assert iso6346.display("BMOU2252750") == "BMOU 2252750"


def test_weights_and_formats_match_the_client_documents():
    assert calc.fmt_mt("26300") == "26.300" and calc.fmt_mt("25920") == "25.920"
    assert calc.fmt_kg("52220") == "52,220.000"
    assert calc.fmt_money("21600") == "21,600.00" and calc.fmt_money("20888") == "20,888.00"
    assert calc.fmt_hs("72044900", "dash") == "7204-4900"      # Packing List
    assert calc.fmt_hs("72044900", "dot") == "7204.4900"       # Form 6 / 9 customs code
    assert calc.fmt_hs("72044900", "plain") == "72044900"      # Form 6 row 8
    assert calc.fmt_date(date(2026, 10, 19)) == "19.10.2026"
    assert calc.fmt_date(date(2026, 10, 19), "slash") == "19/10/2026"
    assert calc.fmt_date(date(2026, 12, 2), "dmy-mon") == "02-Dec-2026"


def test_totals_are_calculated_never_typed():
    g, n = calc.totals([{"gross_kg": "26300.000", "net_kg": "26300.000"},
                        {"gross_kg": "25920.000", "net_kg": "25920.000"}])
    assert (g, n) == (Decimal("52220.000"), Decimal("52220.000"))
    assert calc.bag_net(1046, 2) == Decimal("1044")


def test_money_rounding_is_half_up():
    assert calc.money("2.675") == Decimal("2.68")


def test_field_dictionary_is_consistent():
    cfg = fields.load()
    assert set(cfg["documents"]) == {"SC", "PI", "INV", "PL", "CL", "CTR", "PSIC", "F6", "F9", "COO"}
    for name, f in cfg["fields"].items():
        assert f["source"] in {"tenant", "master", "input", "calc", "number"}, name
        assert f["docs"], name
    assert fields.documents_using("total_net_kg") == ["INV", "PL", "PSIC", "F6", "F9", "COO"]
    assert "bl_number" in fields.fields_for("F6") and "bl_number" not in fields.fields_for("PL")
    # every consistency-group field exists in the dictionary
    for names in cfg["consistency"].values():
        assert set(names) <= set(cfg["fields"])
