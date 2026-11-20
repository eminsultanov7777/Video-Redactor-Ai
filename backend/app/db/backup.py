"""Consistent SQLite backups with verification.

A backup is taken with the SQLite online backup API from a connection that holds
one read transaction, so the copy and the expected row counts describe the same
snapshot even while the worker keeps writing. The copy is verified before it is
promoted to its final name:

* ``PRAGMA integrity_check`` returns ``ok``;
* ``PRAGMA foreign_key_check`` returns no rows;
* the Alembic revision equals the source revision (the head);
* every table's row count equals the snapshot's count.

A sidecar ``.json`` manifest records the SHA-256, size, revision and counts so a
backup can be re-verified later. Rotation and off-device copies are not part of
M0; nothing here deletes existing backups.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.db.engine import connect_raw, validate_database_path
from app.runtime.atomic import atomic_promote_file, atomic_write_json, staged_path


class BackupVerificationError(RuntimeError):
    pass


@dataclass(frozen=True)
class BackupReport:
    path: str
    sha256: str
    size_bytes: int
    revision: str | None
    row_counts: dict[str, int]
    created_at_utc: str


def _user_tables(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row[0] for row in rows]


def _row_counts(connection: sqlite3.Connection) -> dict[str, int]:
    return {
        table: connection.execute(f'SELECT count(*) FROM "{table.replace(chr(34), chr(34) * 2)}"').fetchone()[0]
        for table in _user_tables(connection)
    }


def _revision(connection: sqlite3.Connection) -> str | None:
    if "alembic_version" not in _user_tables(connection):
        return None
    rows = connection.execute("SELECT version_num FROM alembic_version").fetchall()
    return rows[0][0] if len(rows) == 1 else None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_database_file(
    path: Path, *, expected_revision: str | None, expected_counts: dict[str, int] | None
) -> tuple[str | None, dict[str, int]]:
    """Open ``path`` read-only and run every verification; raise on the first failure."""
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise BackupVerificationError(f"backup cannot be opened: {exc}") from exc
    try:
        try:
            integrity = [row[0] for row in connection.execute("PRAGMA integrity_check").fetchall()]
            fk_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            revision = _revision(connection)
            counts = _row_counts(connection)
        except sqlite3.DatabaseError as exc:
            raise BackupVerificationError(f"backup is not a readable SQLite database: {exc}") from exc
    finally:
        connection.close()
    if integrity != ["ok"]:
        raise BackupVerificationError(f"integrity_check failed: {integrity[:5]}")
    if fk_violations:
        raise BackupVerificationError(f"foreign_key_check reported {len(fk_violations)} violation(s)")
    if revision != expected_revision:
        raise BackupVerificationError(f"backup revision {revision!r} differs from expected {expected_revision!r}")
    if expected_counts is not None and counts != expected_counts:
        raise BackupVerificationError(f"backup row counts {counts} differ from the snapshot {expected_counts}")
    return revision, counts


def create_backup(db_path: Path, backups_dir: Path, *, now: datetime | None = None) -> BackupReport:
    source_path = validate_database_path(db_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"database does not exist: {source_path}")
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    backups_dir.mkdir(parents=True, exist_ok=True)
    target = backups_dir / f"studio-{moment.strftime('%Y%m%dT%H%M%S%fZ')}.sqlite"
    if target.exists():
        raise FileExistsError(f"backup already exists: {target}")
    temporary = staged_path(target)

    source = connect_raw(source_path)
    try:
        # One read transaction: the counts and the copied pages come from the same snapshot.
        source.execute("BEGIN")
        expected_revision = _revision(source)
        expected_counts = _row_counts(source)
        destination = sqlite3.connect(str(temporary))
        try:
            source.backup(destination)
            # Store the copy as a self-contained rollback-journal database (no -wal/-shm needed).
            destination.execute("PRAGMA journal_mode = DELETE")
        finally:
            destination.close()
        source.execute("COMMIT")
    finally:
        source.close()

    def _validate(path: Path) -> None:
        check_database_file(path, expected_revision=expected_revision, expected_counts=expected_counts)

    atomic_promote_file(temporary, target, validator=_validate)
    report = BackupReport(
        path=str(target),
        sha256=sha256_file(target),
        size_bytes=target.stat().st_size,
        revision=expected_revision,
        row_counts=expected_counts,
        created_at_utc=moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    )
    atomic_write_json(target.with_suffix(".json"), asdict(report))
    return report


def verify_backup(backup_path: Path) -> BackupReport:
    """Re-verify a backup against its sidecar manifest (hash, revision, counts, integrity)."""
    manifest_path = backup_path.with_suffix(".json")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupVerificationError(f"backup manifest is missing or unreadable: {manifest_path}") from exc
    if sha256_file(backup_path) != manifest.get("sha256"):
        raise BackupVerificationError("backup SHA-256 does not match its manifest")
    check_database_file(
        backup_path, expected_revision=manifest.get("revision"), expected_counts=manifest.get("row_counts")
    )
    return BackupReport(**manifest)
