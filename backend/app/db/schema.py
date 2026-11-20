"""Schema version policy.

* Startup never upgrades an existing schema; :func:`require_schema_at_head`
  refuses any database whose Alembic revision is not the head revision.
* :func:`initialize_database` creates a new database and migrates an *empty*
  file to head. That needs no backup because there is nothing to lose.
* Upgrading an existing database is an explicit command
  (``python -m app db upgrade``) that first makes and verifies a backup.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command
from filelock import FileLock
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.engine import validate_database_path

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class SchemaMismatchError(RuntimeError):
    """The database is missing, uninitialized, or not at the Alembic head revision."""


class DatabaseNotEmptyError(RuntimeError):
    """``initialize_database`` was pointed at a database that already contains objects."""


def alembic_config(db_path: Path) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["db_path"] = validate_database_path(db_path)
    return config


def head_revision() -> str:
    heads = ScriptDirectory(str(MIGRATIONS_DIR)).get_heads()
    if len(heads) != 1:
        raise SchemaMismatchError(f"expected exactly one Alembic head, found {heads}")
    return heads[0]


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def current_revision(db_path: Path) -> str | None:
    """Read the stored revision without creating or modifying the database file."""
    path = validate_database_path(db_path)
    if not path.is_file():
        raise SchemaMismatchError(f"database does not exist: {path}")
    connection = _read_only(path)
    try:
        has_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'"
        ).fetchone()
        rows = connection.execute("SELECT version_num FROM alembic_version").fetchall() if has_table else []
    finally:
        connection.close()
    if not rows:
        return None
    if len(rows) != 1:
        raise SchemaMismatchError(f"alembic_version must hold exactly one row, found {len(rows)}")
    return rows[0][0]


def require_schema_at_head(db_path: Path) -> str:
    found = current_revision(db_path)
    expected = head_revision()
    if found != expected:
        raise SchemaMismatchError(
            f"database schema revision {found!r} is not the head revision {expected!r}; "
            "run 'python -m app db upgrade' (it backs up the database first)"
        )
    return found


def _object_count(path: Path) -> int:
    connection = _read_only(path)
    try:
        return connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
    finally:
        connection.close()


def initialize_database(db_path: Path) -> str:
    """Create a new database (or fill an empty file) and migrate it to head."""
    path = validate_database_path(db_path)
    if path.exists():
        if not path.is_file():
            raise DatabaseNotEmptyError(f"database path is not a file: {path}")
        if _object_count(path) != 0:
            raise DatabaseNotEmptyError(f"{path} already contains schema objects")
    path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(path), "head")
    return head_revision()


def ensure_database(db_path: Path) -> str:
    """Startup rule: create the database if it does not exist, otherwise require head."""
    path = validate_database_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # The API and the worker may start together; only one of them creates the database.
    with FileLock(str(path.with_name(path.name + ".init.lock")), timeout=60):
        if not path.exists():
            return initialize_database(path)
    return require_schema_at_head(path)


def upgrade_database(db_path: Path) -> str:
    """Migrate an existing database to head. Callers must have made a verified backup first."""
    command.upgrade(alembic_config(db_path), "head")
    return require_schema_at_head(db_path)
