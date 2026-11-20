"""Synchronous SQLite access shared by the API and the worker process (ADR-003).

Every connection runs with the driver's implicit transactions disabled and the
required PRAGMAs verified by read-back. Write transactions start with
``BEGIN IMMEDIATE`` so the write lock is taken up front and ``busy_timeout``
applies across processes; read transactions use a deferred ``BEGIN``.
Transactions must stay short and are never held during media or AI work.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

BUSY_TIMEOUT_MS = 10_000
CACHE_SIZE_KIB = -64_000
JOURNAL_SIZE_LIMIT = 67_108_864

#: PRAGMA statements applied to every connection, and the value each must read back as.
REQUIRED_PRAGMAS: tuple[tuple[str, str, object], ...] = (
    ("journal_mode", "WAL", "wal"),
    ("synchronous", "FULL", 2),
    ("foreign_keys", "ON", 1),
    ("busy_timeout", str(BUSY_TIMEOUT_MS), BUSY_TIMEOUT_MS),
    ("cache_size", str(CACHE_SIZE_KIB), CACHE_SIZE_KIB),
    ("journal_size_limit", str(JOURNAL_SIZE_LIMIT), JOURNAL_SIZE_LIMIT),
)

Mode = Literal["write", "read"]


class DatabaseConfigurationError(RuntimeError):
    """A connection could not be configured with the required PRAGMAs or path."""


def validate_database_path(path: Path) -> Path:
    """Require an absolute, local, file-backed database path (WAL needs a local file)."""
    text = str(path)
    if text in ("", ":memory:") or text.startswith("file:"):
        raise DatabaseConfigurationError("the database must be a local file path, not memory or a URI")
    if text.startswith(("\\\\", "//")):
        raise DatabaseConfigurationError("the database cannot be on a UNC, device or network path")
    if not path.is_absolute():
        raise DatabaseConfigurationError("the database path must be absolute")
    resolved = path.resolve(strict=False)
    if str(resolved).startswith(("\\\\", "//")):
        raise DatabaseConfigurationError("the database path resolves to a UNC or network path")
    return resolved


def apply_pragmas(dbapi_connection: Any) -> None:
    """Configure one DBAPI connection and read back every required PRAGMA."""
    dbapi_connection.isolation_level = None
    cursor = dbapi_connection.cursor()
    try:
        for name, value, _expected in REQUIRED_PRAGMAS:
            cursor.execute(f"PRAGMA {name} = {value}")
        verify_pragmas(cursor)
    finally:
        cursor.close()


def read_pragmas(cursor: Any) -> dict[str, object]:
    values: dict[str, object] = {}
    for name, _value, _expected in REQUIRED_PRAGMAS:
        cursor.execute(f"PRAGMA {name}")
        row = cursor.fetchone()
        values[name] = row[0] if row else None
    return values


def verify_pragmas(cursor: Any) -> dict[str, object]:
    values = read_pragmas(cursor)
    mismatches = {
        name: values[name]
        for name, _value, expected in REQUIRED_PRAGMAS
        if (str(values[name]).lower() if name == "journal_mode" else values[name]) != expected
    }
    if mismatches:
        raise DatabaseConfigurationError(f"SQLite PRAGMA read-back mismatch: {mismatches}")
    return values


def create_sqlite_engine(path: Path, *, mode: Mode) -> Engine:
    """One engine per mode. NullPool: a fresh, fully configured connection per use, safe across threads."""
    resolved = validate_database_path(path)
    engine = create_engine(f"sqlite:///{resolved.as_posix()}", poolclass=NullPool)
    begin_sql = "BEGIN IMMEDIATE" if mode == "write" else "BEGIN"

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        apply_pragmas(dbapi_connection)

    @event.listens_for(engine, "begin")
    def _on_begin(connection: Any) -> None:
        connection.exec_driver_sql(begin_sql)

    return engine


def connect_raw(path: Path) -> sqlite3.Connection:
    """A stdlib connection with the same PRAGMAs, for maintenance tools and backups."""
    connection = sqlite3.connect(str(validate_database_path(path)), timeout=BUSY_TIMEOUT_MS / 1000)
    try:
        apply_pragmas(connection)
    except BaseException:
        connection.close()
        raise
    return connection


class Database:
    """Write and read engines for one SQLite file. Construct only after the schema check."""

    def __init__(self, path: Path) -> None:
        self.path = validate_database_path(path)
        self._write = create_sqlite_engine(self.path, mode="write")
        self._read = create_sqlite_engine(self.path, mode="read")

    @contextmanager
    def write(self) -> Iterator[Session]:
        """A ``BEGIN IMMEDIATE`` session committed on success and rolled back on error."""
        with Session(self._write, expire_on_commit=False) as session, session.begin():
            yield session

    @contextmanager
    def read(self) -> Iterator[Session]:
        with Session(self._read, expire_on_commit=False) as session, session.begin():
            yield session

    def dispose(self) -> None:
        self._write.dispose()
        self._read.dispose()
