"""Database plumbing. Framework-free: no Streamlit imports here."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = f"sqlite:///{(ROOT / 'data' / 'export_docs.db').as_posix()}"

_engines: dict[str, Engine] = {}


def database_url() -> str:
    return os.environ.get("DATABASE_URL") or DEFAULT_URL


def get_engine(url: str | None = None, *, immediate: bool = False) -> Engine:
    """Cached engine. `immediate=True` (SQLite only) makes every transaction start with
    BEGIN IMMEDIATE, i.e. take the write lock up front; this is how the Confirm transaction
    serialises number issuing on SQLite, where SELECT ... FOR UPDATE does not exist."""
    url = url or database_url()
    is_sqlite = url.startswith("sqlite")
    immediate = immediate and is_sqlite
    key = f"{url}|immediate" if immediate else url
    if key not in _engines:
        file_db = is_sqlite and ":memory:" not in url
        if file_db:
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False} if is_sqlite else {})
        if is_sqlite:
            @event.listens_for(engine, "connect")
            def _on_connect(dbapi_conn, _):
                if immediate:
                    dbapi_conn.isolation_level = None  # we issue BEGIN ourselves
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA busy_timeout=30000")  # queue behind the current writer
                if file_db:
                    cur.execute("PRAGMA journal_mode=WAL")
                cur.close()

            if immediate:
                @event.listens_for(engine, "begin")
                def _on_begin(conn):
                    conn.exec_driver_sql("BEGIN IMMEDIATE")
        _engines[key] = engine
    return _engines[key]


def dispose_all() -> None:
    for e in _engines.values():
        e.dispose()
    _engines.clear()


@contextmanager
def session_scope(url: str | None = None):
    """Transactional scope: commit on success, roll back on error."""
    session: Session = sessionmaker(get_engine(url), expire_on_commit=False)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def confirm_scope(url: str | None = None):
    """The Confirm transaction. Takes the write lock at BEGIN (SQLite) so numbers are issued
    one at a time; any exception rolls everything back, including issued numbers."""
    session: Session = sessionmaker(get_engine(url, immediate=True), expire_on_commit=False)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def upgrade_to_head(url: str | None = None) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "db" / "alembic"))
    cfg.attributes["connection"] = get_engine(url)
    command.upgrade(cfg, "head")


def init_db(url: str | None = None) -> None:
    """Migrate to head and seed demo data when empty. Safe to call repeatedly.

    Streamlit Community Cloud has an ephemeral disk, so the SQLite file can vanish
    on any restart; this rebuilds it on the next cold start.
    """
    from db.models import Tenant
    from db.seed import seed

    upgrade_to_head(url)
    with session_scope(url) as s:
        if s.scalar(select(Tenant.id).limit(1)) is None:
            seed(s)
        else:
            from services import search
            search.reindex_all(s)       # cheap; keeps the index right after a restore or an upgrade
