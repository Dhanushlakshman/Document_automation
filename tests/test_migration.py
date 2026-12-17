from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text

from db.models import Base
from services import db as dbmod


def _skip_fts(obj, name, type_, reflected, compare_to):
    """The FTS5 virtual table (and its shadow tables) is created by SQL in migration 0005, not by the models."""
    return not (type_ == "table" and name.startswith("search_index"))


def test_migrations_match_models_and_are_recorded(db_url):
    with dbmod.get_engine().connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn, opts={"include_object": _skip_fts}), Base.metadata) == []
        assert conn.execute(text("select version_num from alembic_version")).scalar() == "0006"
        triggers = {r[0] for r in conn.execute(text("select name from sqlite_master where type='trigger'"))}
    assert {"document_confirmed_no_update", "document_confirmed_no_delete",
            "number_issue_no_update", "number_issue_no_delete"} <= triggers


def test_init_db_is_repeatable_on_an_existing_file(db_url):
    dbmod.init_db()   # second start of the app on a persisted SQLite file
    dbmod.init_db()
