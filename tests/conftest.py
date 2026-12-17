import sys
from pathlib import Path

import os

import pytest
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("PDF_ENGINE", "fallback")   # Word takes seconds per file; one test covers it
os.environ.setdefault("BCRYPT_ROUNDS", "4")
os.environ.setdefault("LLM_ENABLED", "0")   # tests fake the model

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import db as dbmod  # noqa: E402


@pytest.fixture()
def db_url(tmp_path, monkeypatch):
    """Fresh migrated + seeded SQLite file per test (exercises the real Alembic migration)."""
    url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "files"))   # never write into the real data/files
    dbmod.dispose_all()
    dbmod.init_db()
    yield url
    dbmod.dispose_all()


@pytest.fixture()
def session(db_url):
    s = sessionmaker(dbmod.get_engine(db_url), expire_on_commit=False)()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
