"""path-safe public project identifiers (M3.0-A remediation)

``projects.id`` stays the immutable internal key that ``jobs.project_id`` and
``ai_usage.project_id`` reference; legacy values (empty string, ``/``, very long
text) are kept exactly but cannot all be used in URL paths. This revision adds
``projects.public_id``: NOT NULL, UNIQUE and CHECK-constrained to canonical
lowercase UUID text. The API exposes it as the resource ``id``.

Each public ID is ``uuid5(PUBLIC_ID_NAMESPACE, id)``, a pure function of the
internal ID. Replaying the migration, restoring a backup and upgrading again,
or downgrading and re-upgrading therefore reproduce the same public IDs. New
projects use the same derivation (``app.projects.service.public_id_for``).

* Preflight (read-only): refuses if a trigger is attached to ``projects`` (the
  rebuild would drop it; custom triggers are unsupported) or the column exists.
* ``ALTER TABLE ADD COLUMN`` (nullable), fill every row, then one batch rebuild
  adds NOT NULL, the unique constraint and the format check.
* Verification in the same transaction: every other project column is
  unchanged, every public ID equals its derivation, ``jobs``/``ai_usage`` row
  counts are unchanged. Any mismatch raises and rolls back.
* Nothing in ``jobs``, ``ai_usage`` or job folders changes.

Downgrade drops the column only if every value still equals its derivation, so
nothing that cannot be recomputed is lost.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-21
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

#: Fixed forever: changing it would change every public project ID.
PUBLIC_ID_NAMESPACE = uuid.UUID("d8facc00-dda0-4c7a-80fe-16d80ee2051d")
_HEX = "[0-9a-f]"
PUBLIC_ID_GLOB = "-".join(_HEX * n for n in (8, 4, 4, 4, 12))
PROJECT_COLUMNS = ("id", "name", "status", "origin", "default_format", "default_language", "version",
                   "created_at", "updated_at", "archived_at")


class PublicIdMigrationError(RuntimeError):
    """Public IDs cannot be added safely; nothing was changed."""


def public_id_for(internal_id: str) -> str:
    return str(uuid.uuid5(PUBLIC_ID_NAMESPACE, internal_id))


def _scalar(sql: str) -> int:
    return op.get_bind().exec_driver_sql(sql).scalar_one()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name='projects'").first():
        raise PublicIdMigrationError(
            "custom trigger(s) are attached to projects; rebuilding the table would drop them. Custom SQLite "
            "triggers on application tables are unsupported. No change was made.")
    if any(row[1] == "public_id" for row in bind.exec_driver_sql("PRAGMA table_info('projects')")):
        raise PublicIdMigrationError("projects.public_id already exists; refusing to overwrite it")

    columns = ", ".join(f'"{name}"' for name in PROJECT_COLUMNS)
    bind.exec_driver_sql(f"CREATE TEMP TABLE m0006_projects AS SELECT {columns} FROM main.projects")
    counts = {table: _scalar(f"SELECT count(*) FROM main.{table}") for table in ("jobs", "ai_usage")}

    op.add_column("projects", sa.Column("public_id", sa.String(length=36), nullable=True))
    update = sa.text("UPDATE projects SET public_id = :public_id WHERE id = :id")
    for (internal_id,) in bind.exec_driver_sql("SELECT id FROM projects").fetchall():
        bind.execute(update, {"public_id": public_id_for(internal_id), "id": internal_id})

    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.alter_column("public_id", existing_type=sa.String(length=36), nullable=False)
        batch_op.create_unique_constraint(batch_op.f("uq_projects_public_id"), ["public_id"])
        batch_op.create_check_constraint(
            batch_op.f("ck_projects_public_id_format"),
            f"length(public_id) = 36 AND public_id GLOB '{PUBLIC_ID_GLOB}'")

    problems: list[str] = []
    changed = _scalar(f"SELECT count(*) FROM (SELECT {columns} FROM temp.m0006_projects "
                      f"EXCEPT SELECT {columns} FROM main.projects)")
    added = _scalar(f"SELECT count(*) FROM (SELECT {columns} FROM main.projects "
                    f"EXCEPT SELECT {columns} FROM temp.m0006_projects)")
    if changed or added:
        problems.append(f"projects: {changed} row(s) lost or changed, {added} unexpected")
    for internal_id, public_id in bind.exec_driver_sql("SELECT id, public_id FROM projects").fetchall():
        if public_id != public_id_for(internal_id):
            problems.append("projects: a public ID does not match its derivation")
            break
    for table, count in counts.items():
        if _scalar(f"SELECT count(*) FROM main.{table}") != count:
            problems.append(f"{table}: row count changed")
    if problems:
        raise PublicIdMigrationError("public ID verification failed; rolled back: " + "; ".join(problems))
    bind.exec_driver_sql("DROP TABLE temp.m0006_projects")


def downgrade() -> None:
    bind = op.get_bind()
    for internal_id, public_id in bind.exec_driver_sql("SELECT id, public_id FROM projects").fetchall():
        if public_id != public_id_for(internal_id):
            raise RuntimeError(
                "cannot downgrade below 0006: a project public ID is not derived from its internal ID and "
                "would be lost; restore the pre-upgrade backup instead")
    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("ck_projects_public_id_format"), type_="check")
        batch_op.drop_constraint(batch_op.f("uq_projects_public_id"), type_="unique")
        batch_op.drop_column("public_id")
