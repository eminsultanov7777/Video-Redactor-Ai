"""Alembic environment: synchronous engine with verified PRAGMAs and ``BEGIN IMMEDIATE``.

Migrations are run programmatically by :mod:`app.db.schema`, which passes the
database path in ``config.attributes["db_path"]``. SQLite migrations use batch mode.
"""

from __future__ import annotations

from pathlib import Path

from alembic import context

from app.db.engine import create_sqlite_engine
from app.db.models import metadata

config = context.config


def run_migrations_online() -> None:
    path = config.attributes.get("db_path")
    if path is None:
        raise RuntimeError("migrations run through 'python -m app db ...', which passes the database path")
    engine = create_sqlite_engine(Path(path), mode="write")
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("offline SQL generation is not supported")
run_migrations_online()
