"""Stage 1: numbering engine. Written before services/numbering.py (CLAUDE.md rule 7)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.models import Document, NumberIssue, NumberSeries, Shipment, Tenant
from services import numbering
from services.db import confirm_scope, session_scope

D_OCT = date(2026, 10, 19)  # the sample documents' date


@pytest.fixture()
def tid(db_url):
    with session_scope() as s:
        return s.scalar(select(Tenant.id))


def issue(tid, series="SC", on_date=D_OCT, **kw):
    with confirm_scope() as s:
        return numbering.issue_numbers(s, tid, series, on_date=on_date, **kw)


def count_issues(series=None):
    with session_scope() as s:
        q = select(func.count()).select_from(NumberIssue)
        if series:
            q = q.where(NumberIssue.series == series)
        return s.scalar(q)


def current(tid, code):
    with session_scope() as s:
        return s.scalar(select(NumberSeries.current_value).where(
            NumberSeries.tenant_id == tid, NumberSeries.series_code == code))


# ---- format and linked series ------------------------------------------------

def test_sc_and_pi_share_one_sequence_in_one_call(tid):
    got = issue(tid, "SC")
    assert set(got) == {"SC", "PI"}
    assert got["SC"].number == "SC2026-113"
    assert got["PI"].number == "PI2026-113"
    assert got["SC"].seq == got["PI"].seq == 113
    assert count_issues() == 2


def test_next_call_continues_the_sequence(tid):
    issue(tid, "SC")
    assert issue(tid, "SC")["SC"].number == "SC2026-114"
    assert current(tid, "SC") == 114 and current(tid, "PI") == 114


def test_invoice_number_matches_sample(tid):
    assert issue(tid, "INV")["INV"].number == "2610-13"


def test_invoice_resets_when_month_changes(tid):
    assert issue(tid, "INV")["INV"].number == "2610-13"
    assert issue(tid, "INV", date(2026, 11, 2))["INV"].number == "2611-01"
    assert issue(tid, "INV", date(2026, 11, 20))["INV"].number == "2611-02"


def test_cannot_issue_into_an_earlier_period(tid):
    issue(tid, "INV", date(2026, 11, 2))
    with pytest.raises(numbering.NumberingError, match="earlier"):
        issue(tid, "INV", D_OCT)
    assert count_issues("INV") == 1


def test_sc_never_resets_across_years(tid):
    assert issue(tid, "SC", date(2027, 1, 5))["SC"].number == "SC2027-113"


def test_linked_series_cannot_be_issued_alone(tid):
    with pytest.raises(numbering.NumberingError, match="linked"):
        issue(tid, "PI")
    assert count_issues() == 0


def test_unknown_series_rejected(tid):
    with pytest.raises(numbering.NumberingError, match="Unknown"):
        issue(tid, "XYZ")


def test_issue_row_records_who_and_is_persisted(tid):
    with session_scope() as s:
        from db.models import AppUser
        uid = s.scalar(select(AppUser.id).where(AppUser.role == "Manager"))
    issue(tid, "SC", issued_by=uid)
    with session_scope() as s:
        rows = s.scalars(select(NumberIssue).order_by(NumberIssue.series)).all()
    assert [(r.series, r.number, r.seq, r.issued_by) for r in rows] == [
        ("PI", "PI2026-113", 113, uid), ("SC", "SC2026-113", 113, uid)]


# ---- no gaps -----------------------------------------------------------------

def test_rollback_consumes_no_number(tid):
    with pytest.raises(RuntimeError):
        with confirm_scope() as s:
            numbering.issue_numbers(s, tid, "SC", on_date=D_OCT)
            raise RuntimeError("confirm failed after issuing")
    assert count_issues() == 0 and current(tid, "SC") == 112
    assert issue(tid, "SC")["SC"].number == "SC2026-113"  # no gap


def test_rollback_in_invoice_period_reset_leaves_period_intact(tid):
    with pytest.raises(RuntimeError):
        with confirm_scope() as s:
            numbering.issue_numbers(s, tid, "INV", on_date=date(2026, 11, 2))
            raise RuntimeError
    assert issue(tid, "INV")["INV"].number == "2610-13"


# ---- idempotent confirm ------------------------------------------------------

def _make_docs(tid):
    with session_scope() as s:
        sh = s.scalar(select(Shipment))
        docs = {t: Document(tenant_id=tid, shipment_id=sh.id, doc_type=t, field_snapshot={})
                for t in ("SC", "PI")}
        s.add_all(docs.values())
        s.flush()
        return {t: d.id for t, d in docs.items()}


def test_repeating_confirm_returns_same_numbers_without_consuming(tid):
    ids = _make_docs(tid)
    first = issue(tid, "SC", document_ids=ids)
    again = issue(tid, "SC", document_ids=ids)
    assert {k: v.number for k, v in first.items()} == {k: v.number for k, v in again.items()}
    assert count_issues() == 2 and current(tid, "SC") == 113
    assert issue(tid, "SC")["SC"].number == "SC2026-114"


# ---- amendment ---------------------------------------------------------------

def test_amendment_adds_suffix_and_never_consumes_a_sequence_value(tid):
    base = issue(tid, "SC")["SC"].number
    assert numbering.with_revision(base, 0) == "SC2026-113"
    assert numbering.with_revision(base, 1) == "SC2026-113 Rev 1"
    assert numbering.with_revision(base, 2) == "SC2026-113 Rev 2"
    with pytest.raises(ValueError):
        numbering.with_revision(base, -1)
    assert current(tid, "SC") == 113 and count_issues() == 2


# ---- tenants -----------------------------------------------------------------

def test_tenants_have_independent_sequences(tid):
    with session_scope() as s:
        t2 = Tenant(name="Other Co")
        s.add(t2)
        s.flush()
        s.add(NumberSeries(tenant_id=t2.id, series_code="SC", pattern="{PREFIX}{YYYY}-{SEQ}", current_value=0))
        t2id = t2.id
    assert issue(t2id, "SC")["SC"].number == "SC2026-1"
    assert issue(tid, "SC")["SC"].number == "SC2026-113"
    with pytest.raises(numbering.NumberingError):  # tenant 2 has no INV series
        issue(t2id, "INV")


# ---- the Stage 1 acceptance test --------------------------------------------

def test_20_concurrent_confirms_give_contiguous_numbers_no_duplicates(tid):
    def confirm(_):
        return issue(tid, "SC")

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(confirm, range(20)))

    sc = sorted(r["SC"].seq for r in results)
    pi = sorted(r["PI"].seq for r in results)
    assert sc == list(range(113, 133)) == pi          # contiguous, none missing
    assert len({r["SC"].number for r in results}) == 20  # no duplicates
    assert all(r["SC"].seq == r["PI"].seq for r in results)  # pairs stay together
    assert count_issues("SC") == 20 and count_issues("PI") == 20
    assert current(tid, "SC") == 132


def test_20_concurrent_invoices_across_a_month_boundary(tid):
    dates = [date(2026, 10, 25) if i < 10 else date(2026, 11, 3) for i in range(20)]

    def go(d):
        try:
            return issue(tid, "INV", d)["INV"]
        except numbering.NumberingError:  # an October request arriving after November won
            return None

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = [r for r in pool.map(go, dates) if r is not None]
    oct_ = sorted(r.seq for r in results if r.number.startswith("2610-"))
    nov = sorted(r.seq for r in results if r.number.startswith("2611-"))
    assert nov == list(range(1, 11))                         # all 10 November invoices, contiguous
    assert oct_ == list(range(13, 13 + len(oct_)))           # October run has no gap
    assert len({r.number for r in results}) == len(results)  # no duplicates
    assert count_issues("INV") == len(results)               # rejected requests consumed nothing


# ---- PRD numbering features: tokens, padding, preview, starting number, audit --------------

def test_pattern_tokens_and_zero_padding():
    f = numbering.format_number
    assert f("{PREFIX}{YYYY}-{SEQ:3}", 113, D_OCT, "SC") == "SC2026-113"
    assert f("{YY}{MM}-{SEQ:2}", 13, D_OCT) == "2610-13"
    assert f("{PREFIX}/{YY}{MM}{DD}/{SEQ:4}", 7, D_OCT, "INV") == "INV/261019/0007"
    assert f("A{SEQ}", 12, D_OCT) == "A12"


@pytest.mark.parametrize("bad", ["SC{YYYY}", "SC{FOO}-{SEQ}", "SC{SEQ", ""])
def test_invalid_patterns_rejected(bad):
    with pytest.raises(numbering.NumberingError):
        numbering.validate_pattern(bad)


def test_preview_next_three_consumes_nothing(tid):
    with session_scope() as s:
        assert numbering.preview_next(s, tid, "SC", on_date=D_OCT) == ["SC2026-113", "SC2026-114", "SC2026-115"]
        assert numbering.preview_next(s, tid, "INV", on_date=D_OCT) == ["2610-13", "2610-14", "2610-15"]
        # after a month change the preview restarts
        assert numbering.preview_next(s, tid, "INV", on_date=date(2026, 11, 1))[0] == "2611-01"
        # a candidate pattern can be previewed before saving it
        assert numbering.preview_next(s, tid, "SC", on_date=D_OCT, pattern="X{SEQ:5}")[0] == "X00113"
    assert count_issues() == 0 and current(tid, "SC") == 112


def test_last_issued(tid):
    with session_scope() as s:
        assert numbering.last_issued(s, tid, "SC") is None
    issue(tid, "SC")
    issue(tid, "SC")
    with session_scope() as s:
        assert numbering.last_issued(s, tid, "SC") == "SC2026-114"
        assert numbering.last_issued(s, tid, "PI") == "PI2026-114"


def test_admin_starting_number_and_pattern_change_take_effect_next_document(tid):
    from db.models import AuditLog, AppUser
    with session_scope() as s:
        admin = s.scalar(select(AppUser.id).where(AppUser.role == "Tenant Admin"))
        numbering.update_series(s, tid, "SC", actor_id=admin, start_number=250, pattern="{PREFIX}-{SEQ:4}")
        numbering.update_series(s, tid, "PI", actor_id=admin, pattern="{PREFIX}-{SEQ:4}")
    got = issue(tid, "SC")
    assert got["SC"].number == "SC-0250" and got["PI"].number == "PI-0250"  # PI follows the linked series
    with session_scope() as s:
        logs = s.scalars(select(AuditLog).where(AuditLog.action == "numbering.update_series")).all()
    assert len(logs) == 2 and logs[0].before["current_value"] == 112 and logs[0].after["current_value"] == 249


def test_changing_pattern_after_numbers_issued_needs_confirmation(tid):
    issue(tid, "SC")
    with session_scope() as s:
        with pytest.raises(numbering.NumberingError, match="confirm"):
            numbering.update_series(s, tid, "SC", actor_id=None, pattern="{PREFIX}-{SEQ}")
        numbering.update_series(s, tid, "SC", actor_id=None, pattern="{PREFIX}-{SEQ}", confirmed=True)
        with pytest.raises(numbering.NumberingError):
            numbering.update_series(s, tid, "SC", actor_id=None, pattern="no-seq-token", confirmed=True)
        with pytest.raises(numbering.NumberingError):
            numbering.update_series(s, tid, "SC", actor_id=None, start_number=0)
