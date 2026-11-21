"""Alembic environment: synchronous engine with verified PRAGMAs and ``BEGIN IMMEDIATE``.

Migrations are run programmatically by :mod:`app.db.schema`, which passes the
database path in ``config.attributes["db_path"]``. SQLite migrations use batch mode.
All pending revisions run in one ``BEGIN IMMEDIATE`` transaction with foreign keys
deferred to a full ``PRAGMA foreign_key_check`` before commit.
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
            # SQLite's documented table-rebuild procedure: foreign keys are off while batch mode
            # recreates a referenced table (``jobs``), and checked in full before commit. The PRAGMA
            # is a no-op inside a transaction, so it runs on the driver connection before BEGIN.
            driver = connection.connection.driver_connection
            driver.execute("PRAGMA foreign_keys = OFF")
            try:
                # transactional_ddl: SQLite DDL is transactional, so every pending revision runs in
                # one transaction (Alembic's SQLite default commits after each revision).
                context.configure(connection=connection, target_metadata=metadata, render_as_batch=True,
                                  transactional_ddl=True)
                with context.begin_transaction():
                    context.run_migrations()
                    violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                    if violations:  # raising here rolls the whole migration run back
                        tables = sorted({row[0] for row in violations})
                        raise RuntimeError(f"migration left foreign key violations in {tables}; rolled back")
            finally:
                driver.execute("PRAGMA foreign_keys = ON")
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("offline SQL generation is not supported")
run_migrations_online()
