"""Numbering engine (ARCHITECTURE.md section 7). CLAUDE.md rule 2: numbers are issued only here,
inside the Confirm transaction (use services.db.confirm_scope).

How the guarantees hold:
* Lock first: a no-op UPDATE on the series row takes the row/write lock before we read the
  counter, so two confirms can never read the same value. (On SQLite confirm_scope has
  already taken the write lock at BEGIN; on PostgreSQL this UPDATE locks the row.)
* No gaps: the counter bump and the number_issue inserts live in the caller's transaction.
  If it rolls back, nothing was consumed.
* No duplicates: UNIQUE(tenant_id, series, number) is the backstop.
* Every query filters on tenant_id.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from db.models import NumberIssue, NumberSeries
from services import audit


class NumberingError(Exception):
    pass


@dataclass(frozen=True)
class IssuedNumber:
    series: str
    number: str
    seq: int


_TOKEN = re.compile(r"\{(PREFIX|YYYY|YY|MM|DD|SEQ)(?::(\d+))?\}")


def validate_pattern(pattern: str) -> None:
    """Tokens: {PREFIX} {YYYY} {YY} {MM} {DD} {SEQ} or {SEQ:n} (zero-padded to n digits)."""
    if not any(m.group(1) == "SEQ" for m in _TOKEN.finditer(pattern)):
        raise NumberingError("Pattern must contain {SEQ}")
    leftover = _TOKEN.sub("", pattern)
    if "{" in leftover or "}" in leftover:
        raise NumberingError("Pattern has an unknown token; allowed: PREFIX YYYY YY MM DD SEQ")


def format_number(pattern: str, seq: int, on_date: date, prefix: str = "") -> str:
    def sub(m: re.Match) -> str:
        tok, width = m.group(1), m.group(2)
        if tok == "PREFIX":
            return prefix
        if tok == "YYYY":
            return f"{on_date.year:04d}"
        if tok == "YY":
            return f"{on_date.year % 100:02d}"
        if tok == "MM":
            return f"{on_date.month:02d}"
        if tok == "DD":
            return f"{on_date.day:02d}"
        return str(seq).zfill(int(width)) if width else str(seq)
    return _TOKEN.sub(sub, pattern)


def period_key(reset_rule: str, on_date: date) -> str | None:
    if reset_rule == "monthly":
        return f"{on_date.year % 100:02d}{on_date.month:02d}"
    if reset_rule == "yearly":
        return f"{on_date.year:04d}"
    return None  # "never"


def with_revision(number: str, revision: int) -> str:
    """Amendment label. Pure: a revision never consumes a new sequence value."""
    if revision < 0:
        raise ValueError("revision must be >= 0")
    return number if revision == 0 else f"{number} Rev {revision}"


def issue_numbers(
    session: Session,
    tenant_id: int,
    series: str,
    *,
    on_date: date | None = None,
    issued_by: int | None = None,
    document_ids: dict[str, int] | None = None,
) -> dict[str, IssuedNumber]:
    """Issue the next number for `series` (and every series linked to it, e.g. SC -> PI).

    Call only inside the Confirm transaction. Returns {series_code: IssuedNumber}.
    `document_ids` ({series_code: document.id}) makes the call idempotent: if those
    documents already hold issued numbers, they are returned and nothing new is consumed.
    """
    on_date = on_date or date.today()

    locked = session.execute(
        update(NumberSeries)
        .where(NumberSeries.tenant_id == tenant_id, NumberSeries.series_code == series)
        .values(current_value=NumberSeries.current_value)
    ).rowcount
    if not locked:
        raise NumberingError(f"Unknown series '{series}' for this tenant")

    base = session.scalars(
        select(NumberSeries)
        .where(NumberSeries.tenant_id == tenant_id, NumberSeries.series_code == series)
        .execution_options(populate_existing=True)
    ).one()
    if base.linked_series:
        raise NumberingError(f"'{series}' is linked to '{base.linked_series}'; issue '{base.linked_series}'")

    members = [base] + list(session.scalars(
        select(NumberSeries)
        .where(NumberSeries.tenant_id == tenant_id, NumberSeries.linked_series == series)
        .order_by(NumberSeries.id)
        .execution_options(populate_existing=True)
    ))

    if document_ids:
        existing = session.scalars(select(NumberIssue).where(
            NumberIssue.tenant_id == tenant_id,
            NumberIssue.document_id.in_(document_ids.values()),
        )).all()
        if existing:
            got = {r.series: IssuedNumber(r.series, r.number, r.seq) for r in existing}
            if set(got) != {m.series_code for m in members}:
                raise NumberingError("Documents hold a partial set of numbers; refusing to issue more")
            return got

    seq, pk = _next_seq(base, on_date)
    out: dict[str, IssuedNumber] = {}
    for m in members:
        m.current_value = seq
        m.period_key = pk
        number = format_number(m.pattern, seq, on_date, prefix=m.series_code)
        session.add(NumberIssue(
            tenant_id=tenant_id, series=m.series_code, number=number, seq=seq, issued_by=issued_by,
            document_id=(document_ids or {}).get(m.series_code),
        ))
        out[m.series_code] = IssuedNumber(m.series_code, number, seq)
    session.flush()
    return out


def _next_seq(base: NumberSeries, on_date: date) -> tuple[int, str | None]:
    pk = period_key(base.reset_rule, on_date)
    counter = base.current_value
    if pk is not None and base.period_key != pk:
        if base.period_key is not None and pk < base.period_key:
            raise NumberingError(
                f"Cannot issue '{base.series_code}' for period {pk}: an earlier period than {base.period_key}")
        counter = 0
    return counter + 1, pk


def preview_next(session: Session, tenant_id: int, series: str, *, count: int = 3,
                 on_date: date | None = None, pattern: str | None = None) -> list[str]:
    """The next `count` numbers a series WOULD issue. Read-only: consumes nothing."""
    on_date = on_date or date.today()
    base = session.scalar(select(NumberSeries).where(
        NumberSeries.tenant_id == tenant_id, NumberSeries.series_code == series))
    if base is None:
        raise NumberingError(f"Unknown series '{series}' for this tenant")
    pat = pattern or base.pattern
    validate_pattern(pat)
    seq, _ = _next_seq(base, on_date)
    return [format_number(pat, seq + i, on_date, prefix=series) for i in range(count)]


def last_issued(session: Session, tenant_id: int, series: str) -> str | None:
    """'What was the last sales contract number?'"""
    return session.scalar(
        select(NumberIssue.number)
        .where(NumberIssue.tenant_id == tenant_id, NumberIssue.series == series)
        .order_by(NumberIssue.id.desc()).limit(1))


def update_series(session: Session, tenant_id: int, series: str, *, actor_id: int | None,
                  pattern: str | None = None, reset_rule: str | None = None,
                  start_number: int | None = None, confirmed: bool = False) -> NumberSeries:
    """Admin change to a series. Starting number N means the next issued number is N.
    Changing the pattern or reset rule once numbers have been issued needs `confirmed=True`
    (PRD rule 5); every change is written to the audit log."""
    row = session.scalar(select(NumberSeries).where(
        NumberSeries.tenant_id == tenant_id, NumberSeries.series_code == series))
    if row is None:
        raise NumberingError(f"Unknown series '{series}' for this tenant")
    if reset_rule is not None and reset_rule not in ("never", "monthly", "yearly"):
        raise NumberingError("reset_rule must be never, monthly or yearly")
    if pattern is not None:
        validate_pattern(pattern)
    if start_number is not None and start_number < 1:
        raise NumberingError("Starting number must be >= 1")
    already_used = session.scalar(select(NumberIssue.id).where(
        NumberIssue.tenant_id == tenant_id, NumberIssue.series == series).limit(1)) is not None
    changing_format = (pattern not in (None, row.pattern)) or (reset_rule not in (None, row.reset_rule))
    if changing_format and already_used and not confirmed:
        raise NumberingError("Numbers were already issued in this series; confirm the change explicitly")
    before = {"pattern": row.pattern, "reset_rule": row.reset_rule, "current_value": row.current_value}
    if pattern is not None:
        row.pattern = pattern
    if reset_rule is not None:
        row.reset_rule = reset_rule
    if start_number is not None:
        row.current_value = start_number - 1
    for linked in session.scalars(select(NumberSeries).where(
            NumberSeries.tenant_id == tenant_id, NumberSeries.linked_series == series)):
        if start_number is not None:
            linked.current_value = start_number - 1
        if reset_rule is not None:
            linked.reset_rule = reset_rule
    session.flush()
    audit.log(session, tenant_id, actor_id, "numbering.update_series", "number_series", row.id, before,
              {"pattern": row.pattern, "reset_rule": row.reset_rule, "current_value": row.current_value})
    return row
