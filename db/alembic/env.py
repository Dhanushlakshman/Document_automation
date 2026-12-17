from alembic import context
from sqlalchemy import create_engine, event

from db.models import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    from services.db import database_url
    return config.get_main_option("sqlalchemy.url") or database_url()


def run_migrations_online() -> None:
    engine = config.attributes.get("connection") or create_engine(_url())
    if hasattr(engine, "connect"):
        with engine.connect() as conn:
            if conn.dialect.name == "sqlite":
                conn.exec_driver_sql("PRAGMA foreign_keys=OFF")  # batch ops recreate tables
                conn.commit()  # end the implicit transaction so Alembic manages its own
            context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
            conn.commit()
    else:
        context.configure(connection=engine, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
