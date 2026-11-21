"""research sources and immutable snapshots (M3.0-B)

Adds two new tables and changes no existing table or row:

* ``sources``: a research source admitted to a project (``projects.id``,
  ``ON DELETE RESTRICT``). It has an internal INTEGER key and a public UUID.
  Provenance columns are immutable; only the lifecycle columns change.
* ``source_snapshots``: immutable captured content of a source (``sources.id``,
  ``ON DELETE RESTRICT``) as exact UTF-8 bytes in a BLOB, with backend-computed
  SHA-256 and size. The version is unique per source.

Application-defined triggers enforce immutability in SQLite itself:

* ``trg_source_snapshots_no_update`` and ``trg_source_snapshots_no_delete``:
  every UPDATE or DELETE of a snapshot aborts.
* ``trg_sources_no_delete``: sources are never deleted.
* ``trg_sources_provenance_immutable``: UPDATE of an identity or provenance
  column aborts.

A future migration that rebuilds either table must recreate these triggers.
Downgrade refuses while any source exists, because dropping the tables would
destroy evidence. Restore the pre-upgrade backup instead.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_HEX = "[0-9a-f]"
_UUID_GLOB = "-".join(_HEX * n for n in (8, 4, 4, 4, 12))
_SHA256_GLOB = _HEX * 64
_UUID_CHECK = f"length(public_id) = 36 AND public_id GLOB '{_UUID_GLOB}'"


def _digest_check(column: str) -> str:
    return f"{column} IS NULL OR (length({column}) = 64 AND {column} GLOB '{_SHA256_GLOB}')"


PROVENANCE_COLUMNS = ("id", "public_id", "project_id", "title", "url", "source_category", "publisher", "author",
                      "published_on", "created_at", "admission_idempotency_key", "admission_request_sha256")

TRIGGERS = {
    "trg_source_snapshots_no_update":
        "CREATE TRIGGER trg_source_snapshots_no_update BEFORE UPDATE ON source_snapshots "
        "BEGIN SELECT RAISE(ABORT, 'source snapshots are immutable'); END",
    "trg_source_snapshots_no_delete":
        "CREATE TRIGGER trg_source_snapshots_no_delete BEFORE DELETE ON source_snapshots "
        "BEGIN SELECT RAISE(ABORT, 'source snapshots are immutable'); END",
    "trg_sources_no_delete":
        "CREATE TRIGGER trg_sources_no_delete BEFORE DELETE ON sources "
        "BEGIN SELECT RAISE(ABORT, 'sources cannot be deleted'); END",
    "trg_sources_provenance_immutable":
        f"CREATE TRIGGER trg_sources_provenance_immutable BEFORE UPDATE OF {', '.join(PROVENANCE_COLUMNS)} "
        "ON sources BEGIN SELECT RAISE(ABORT, 'source provenance is immutable'); END",
}


def upgrade() -> None:
    bind = op.get_bind()
    existing = {row[0] for row in bind.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE name IN ('sources', 'source_snapshots')")}
    if existing:
        raise RuntimeError(f"tables {sorted(existing)} already exist; refusing to guess how to merge them")

    op.create_table(
        "sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("public_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=40), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=True),
        sa.Column("source_category", sa.String(length=24), nullable=False),
        sa.Column("publisher", sa.String(length=300), nullable=True),
        sa.Column("author", sa.String(length=300), nullable=True),
        sa.Column("published_on", sa.String(length=10), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.String(length=27), nullable=False),
        sa.Column("updated_at", sa.String(length=27), nullable=False),
        sa.Column("archived_at", sa.String(length=27), nullable=True),
        sa.Column("admission_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("admission_request_sha256", sa.String(length=64), nullable=True),
        sa.CheckConstraint(_UUID_CHECK, name=op.f("ck_sources_public_id_format")),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 300", name=op.f("ck_sources_title_length")),
        sa.CheckConstraint("url IS NULL OR (length(url) BETWEEN 1 AND 2048 AND "
                           "(url GLOB 'http://?*' OR url GLOB 'https://?*'))", name=op.f("ck_sources_url_scheme")),
        sa.CheckConstraint("source_category IN ('official', 'licensed', 'user_provided', 'secondary', 'unknown')",
                           name=op.f("ck_sources_source_category")),
        sa.CheckConstraint("publisher IS NULL OR length(publisher) BETWEEN 1 AND 300",
                           name=op.f("ck_sources_publisher_length")),
        sa.CheckConstraint("author IS NULL OR length(author) BETWEEN 1 AND 300", name=op.f("ck_sources_author_length")),
        sa.CheckConstraint("published_on IS NULL OR published_on GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'",
                           name=op.f("ck_sources_published_on_format")),
        sa.CheckConstraint("status IN ('active', 'archived')", name=op.f("ck_sources_status")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_sources_version_positive")),
        sa.CheckConstraint("(status = 'archived') = (archived_at IS NOT NULL)",
                           name=op.f("ck_sources_archived_at_consistency")),
        sa.CheckConstraint("(admission_idempotency_key IS NULL) = (admission_request_sha256 IS NULL)",
                           name=op.f("ck_sources_admission_idempotency_pair")),
        sa.CheckConstraint(_digest_check("admission_request_sha256"),
                           name=op.f("ck_sources_admission_request_sha256_format")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_sources_project_id_projects"),
                                ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources")),
        sa.UniqueConstraint("admission_idempotency_key", name=op.f("uq_sources_admission_idempotency_key")),
        sa.UniqueConstraint("public_id", name=op.f("uq_sources_public_id")),
    )
    op.create_index(op.f("ix_sources_project_id_created_at"), "sources", ["project_id", "created_at"], unique=False)

    op.create_table(
        "source_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("public_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("captured_at", sa.String(length=27), nullable=False),
        sa.Column("capture_method", sa.String(length=16), nullable=False),
        sa.Column("content_type", sa.String(length=32), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("retrieved_at", sa.String(length=27), nullable=True),
        sa.Column("capture_note", sa.String(length=1000), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("request_sha256", sa.String(length=64), nullable=True),
        sa.CheckConstraint(_UUID_CHECK, name=op.f("ck_source_snapshots_public_id_format")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_source_snapshots_version_positive")),
        sa.CheckConstraint("capture_method IN ('manual')", name=op.f("ck_source_snapshots_capture_method")),
        sa.CheckConstraint("content_type IN ('text/plain', 'text/markdown', 'text/html', 'application/json')",
                           name=op.f("ck_source_snapshots_content_type")),
        sa.CheckConstraint("typeof(content) = 'blob' AND size_bytes = length(content) AND "
                           "size_bytes BETWEEN 1 AND 1000000", name=op.f("ck_source_snapshots_content_size")),
        sa.CheckConstraint(f"length(sha256) = 64 AND sha256 GLOB '{_SHA256_GLOB}'",
                           name=op.f("ck_source_snapshots_sha256_format")),
        sa.CheckConstraint("capture_note IS NULL OR length(capture_note) BETWEEN 1 AND 1000",
                           name=op.f("ck_source_snapshots_capture_note_length")),
        sa.CheckConstraint("(idempotency_key IS NULL) = (request_sha256 IS NULL)",
                           name=op.f("ck_source_snapshots_idempotency_pair")),
        sa.CheckConstraint(_digest_check("request_sha256"), name=op.f("ck_source_snapshots_request_sha256_format")),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], name=op.f("fk_source_snapshots_source_id_sources"),
                                ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_source_snapshots")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_source_snapshots_idempotency_key")),
        sa.UniqueConstraint("public_id", name=op.f("uq_source_snapshots_public_id")),
        sa.UniqueConstraint("source_id", "version", name=op.f("uq_source_snapshots_source_id_version")),
    )
    for statement in TRIGGERS.values():
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    bind = op.get_bind()
    sources = bind.exec_driver_sql("SELECT count(*) FROM sources").scalar_one()
    if sources:
        raise RuntimeError(
            f"cannot downgrade below 0007: {sources} source(s) with immutable snapshots exist; dropping them would "
            "destroy evidence. Restore the pre-upgrade backup instead.")
    for name in TRIGGERS:
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_table("source_snapshots")
    op.drop_index(op.f("ix_sources_project_id_created_at"), table_name="sources")
    op.drop_table("sources")
