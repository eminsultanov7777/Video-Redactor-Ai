"""research foundation: sources, snapshots, packages, claims, plans, approvals (M3.0-B)

Adds nine new tables. No existing table or row changes.

* ``sources`` and ``source_snapshots``: admitted sources, and immutable captures whose bytes live in private
  create-only files under ``DATA_ROOT`` (``artifact_path``), with backend-computed SHA-256 and size.
* ``research_packages`` and ``research_package_versions``, ``claims``, ``claim_evidence``: immutable package
  versions with claims citing exact snapshots (by hash) through validated locators.
* ``content_plans`` and ``content_plan_versions``: immutable plan versions built on one exact package version.
* ``approvals``: append-only human decisions bound to a version's ``content_sha256``.

Every foreign key is ``ON DELETE RESTRICT``. Application-defined triggers (``TRIGGERS``) make snapshots, versions,
claims, evidence and approvals immutable, make packages and plans non-deletable and non-editable, forbid
deleting sources, and freeze source provenance. A future migration that rebuilds any of these tables must
recreate its triggers.

Downgrade refuses while any research row exists, because dropping the tables would destroy evidence and
decisions. Restore the pre-upgrade backup instead. Artifact files under ``DATA_ROOT`` are never touched by
migrations.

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

NEW_TABLES = ("sources", "source_snapshots", "research_packages", "research_package_versions", "claims",
              "claim_evidence", "content_plans", "content_plan_versions", "approvals")
IMMUTABLE_TABLES = ("source_snapshots", "research_package_versions", "claims", "claim_evidence",
                    "content_plan_versions", "approvals", "research_packages", "content_plans")
SOURCE_PROVENANCE = ("id", "public_id", "project_id", "kind", "title", "url", "source_category", "rights_status",
                     "terms_note", "publisher", "author", "published_on", "origin_policy", "created_at",
                     "admission_idempotency_key", "admission_request_sha256")


def _triggers() -> dict[str, str]:
    triggers = {}
    for table in IMMUTABLE_TABLES:
        for event in ("UPDATE", "DELETE"):
            name = f"trg_{table}_no_{event.lower()}"
            triggers[name] = (f"CREATE TRIGGER {name} BEFORE {event} ON {table} "
                              f"BEGIN SELECT RAISE(ABORT, '{table} rows are immutable'); END")
    triggers["trg_sources_no_delete"] = ("CREATE TRIGGER trg_sources_no_delete BEFORE DELETE ON sources "
                                         "BEGIN SELECT RAISE(ABORT, 'sources cannot be deleted'); END")
    triggers["trg_sources_provenance_immutable"] = (
        f"CREATE TRIGGER trg_sources_provenance_immutable BEFORE UPDATE OF {', '.join(SOURCE_PROVENANCE)} "
        "ON sources BEGIN SELECT RAISE(ABORT, 'source provenance is immutable'); END")
    return triggers


TRIGGERS = _triggers()


def upgrade() -> None:
    bind = op.get_bind()
    existing = sorted(row[0] for row in bind.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type = 'table'") if row[0] in NEW_TABLES)
    if existing:
        raise RuntimeError(f"tables {existing} already exist; refusing to guess how to merge them")
    op.create_table('content_plans',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('project_id', sa.String(length=40), nullable=False),
    sa.Column('title', sa.String(length=300), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_content_plans_public_id_format')),
    sa.CheckConstraint('length(title) BETWEEN 1 AND 300', name=op.f('ck_content_plans_title_length')),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_content_plans_project_id_projects'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_content_plans')),
    sa.UniqueConstraint('public_id', name=op.f('uq_content_plans_public_id'))
    )
    op.create_index(op.f('ix_content_plans_project_id_created_at'), 'content_plans', ['project_id', 'created_at'], unique=False)

    op.create_table('research_packages',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('project_id', sa.String(length=40), nullable=False),
    sa.Column('title', sa.String(length=300), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_research_packages_public_id_format')),
    sa.CheckConstraint('length(title) BETWEEN 1 AND 300', name=op.f('ck_research_packages_title_length')),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_research_packages_project_id_projects'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_research_packages')),
    sa.UniqueConstraint('public_id', name=op.f('uq_research_packages_public_id'))
    )
    op.create_index(op.f('ix_research_packages_project_id_created_at'), 'research_packages', ['project_id', 'created_at'], unique=False)

    op.create_table('sources',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('project_id', sa.String(length=40), nullable=False),
    sa.Column('kind', sa.String(length=8), nullable=False),
    sa.Column('title', sa.String(length=300), nullable=False),
    sa.Column('url', sa.String(length=2048), nullable=True),
    sa.Column('source_category', sa.String(length=24), nullable=False),
    sa.Column('rights_status', sa.String(length=24), nullable=False),
    sa.Column('terms_note', sa.String(length=1000), nullable=True),
    sa.Column('publisher', sa.String(length=300), nullable=True),
    sa.Column('author', sa.String(length=300), nullable=True),
    sa.Column('published_on', sa.String(length=10), nullable=True),
    sa.Column('origin_policy', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.Column('updated_at', sa.String(length=27), nullable=False),
    sa.Column('archived_at', sa.String(length=27), nullable=True),
    sa.Column('admission_idempotency_key', sa.String(length=128), nullable=True),
    sa.Column('admission_request_sha256', sa.String(length=64), nullable=True),
    sa.CheckConstraint("(status = 'archived') = (archived_at IS NOT NULL)", name=op.f('ck_sources_archived_at_consistency')),
    sa.CheckConstraint("admission_request_sha256 IS NULL OR (length(admission_request_sha256) = 64 AND admission_request_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]')", name=op.f('ck_sources_admission_request_sha256_format')),
    sa.CheckConstraint("kind <> 'url' OR url IS NOT NULL", name=op.f('ck_sources_url_kind_has_url')),
    sa.CheckConstraint("kind IN ('url', 'text', 'file')", name=op.f('ck_sources_kind')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_sources_public_id_format')),
    sa.CheckConstraint("origin_policy IN ('manual')", name=op.f('ck_sources_origin_policy')),
    sa.CheckConstraint("published_on IS NULL OR published_on GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'", name=op.f('ck_sources_published_on_format')),
    sa.CheckConstraint("rights_status IN ('unknown', 'public_reference', 'licensed', 'user_owned', 'restricted')", name=op.f('ck_sources_rights_status')),
    sa.CheckConstraint("source_category IN ('official', 'licensed', 'user_provided', 'secondary', 'unknown')", name=op.f('ck_sources_source_category')),
    sa.CheckConstraint("status IN ('active', 'archived')", name=op.f('ck_sources_status')),
    sa.CheckConstraint("url IS NULL OR (length(url) BETWEEN 1 AND 2048 AND (url GLOB 'http://?*' OR url GLOB 'https://?*'))", name=op.f('ck_sources_url_scheme')),
    sa.CheckConstraint('(admission_idempotency_key IS NULL) = (admission_request_sha256 IS NULL)', name=op.f('ck_sources_admission_idempotency_pair')),
    sa.CheckConstraint('author IS NULL OR length(author) BETWEEN 1 AND 300', name=op.f('ck_sources_author_length')),
    sa.CheckConstraint('length(title) BETWEEN 1 AND 300', name=op.f('ck_sources_title_length')),
    sa.CheckConstraint('publisher IS NULL OR length(publisher) BETWEEN 1 AND 300', name=op.f('ck_sources_publisher_length')),
    sa.CheckConstraint('terms_note IS NULL OR length(terms_note) BETWEEN 1 AND 1000', name=op.f('ck_sources_terms_note_length')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_sources_version_positive')),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_sources_project_id_projects'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sources')),
    sa.UniqueConstraint('admission_idempotency_key', name=op.f('uq_sources_admission_idempotency_key')),
    sa.UniqueConstraint('public_id', name=op.f('uq_sources_public_id'))
    )
    op.create_index(op.f('ix_sources_project_id_created_at'), 'sources', ['project_id', 'created_at'], unique=False)

    op.create_table('research_package_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('package_id', sa.Integer(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('topic', sa.String(length=500), nullable=False),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('content_sha256', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("length(content_sha256) = 64 AND content_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_research_package_versions_content_sha256_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_research_package_versions_public_id_format')),
    sa.CheckConstraint('length(topic) BETWEEN 1 AND 500', name=op.f('ck_research_package_versions_topic_length')),
    sa.CheckConstraint('summary IS NULL OR length(summary) BETWEEN 1 AND 20000', name=op.f('ck_research_package_versions_summary_length')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_research_package_versions_version_positive')),
    sa.ForeignKeyConstraint(['package_id'], ['research_packages.id'], name=op.f('fk_research_package_versions_package_id_research_packages'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_research_package_versions')),
    sa.UniqueConstraint('package_id', 'version', name=op.f('uq_research_package_versions_package_id_version')),
    sa.UniqueConstraint('public_id', name=op.f('uq_research_package_versions_public_id'))
    )
    op.create_table('source_snapshots',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('captured_at', sa.String(length=27), nullable=False),
    sa.Column('capture_method', sa.String(length=16), nullable=False),
    sa.Column('content_type', sa.String(length=32), nullable=False),
    sa.Column('artifact_path', sa.String(length=512), nullable=False),
    sa.Column('size_bytes', sa.Integer(), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('original_filename', sa.String(length=255), nullable=True),
    sa.Column('retrieved_at', sa.String(length=27), nullable=True),
    sa.Column('capture_note', sa.String(length=1000), nullable=True),
    sa.Column('idempotency_key', sa.String(length=128), nullable=True),
    sa.Column('request_sha256', sa.String(length=64), nullable=True),
    sa.CheckConstraint("(capture_method = 'manual_text' AND content_type IN ('text/plain', 'text/markdown', 'text/html', 'application/json') AND size_bytes BETWEEN 1 AND 1000000) OR (capture_method = 'manual_file' AND content_type IN ('application/pdf', 'image/png', 'image/jpeg') AND size_bytes BETWEEN 1 AND 10000000)", name=op.f('ck_source_snapshots_capture_type_size')),
    sa.CheckConstraint("artifact_path GLOB 'projects/*' AND artifact_path NOT GLOB '*..*' AND artifact_path NOT GLOB '*\\*' AND length(artifact_path) <= 512", name=op.f('ck_source_snapshots_artifact_path_safe')),
    sa.CheckConstraint("content_type IN ('text/plain', 'text/markdown', 'text/html', 'application/json', 'application/pdf', 'image/png', 'image/jpeg')", name=op.f('ck_source_snapshots_content_type')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_source_snapshots_public_id_format')),
    sa.CheckConstraint("length(sha256) = 64 AND sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_source_snapshots_sha256_format')),
    sa.CheckConstraint("request_sha256 IS NULL OR (length(request_sha256) = 64 AND request_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]')", name=op.f('ck_source_snapshots_request_sha256_format')),
    sa.CheckConstraint('(idempotency_key IS NULL) = (request_sha256 IS NULL)', name=op.f('ck_source_snapshots_idempotency_pair')),
    sa.CheckConstraint('capture_note IS NULL OR length(capture_note) BETWEEN 1 AND 1000', name=op.f('ck_source_snapshots_capture_note_length')),
    sa.CheckConstraint('original_filename IS NULL OR length(original_filename) BETWEEN 1 AND 255', name=op.f('ck_source_snapshots_original_filename_length')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_source_snapshots_version_positive')),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], name=op.f('fk_source_snapshots_source_id_sources'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_source_snapshots')),
    sa.UniqueConstraint('artifact_path', name=op.f('uq_source_snapshots_artifact_path')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_source_snapshots_idempotency_key')),
    sa.UniqueConstraint('public_id', name=op.f('uq_source_snapshots_public_id')),
    sa.UniqueConstraint('source_id', 'version', name=op.f('uq_source_snapshots_source_id_version'))
    )
    op.create_table('claims',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('package_version_id', sa.Integer(), nullable=False),
    sa.Column('ordinal', sa.Integer(), nullable=False),
    sa.Column('statement', sa.String(length=1000), nullable=False),
    sa.Column('criticality', sa.String(length=16), nullable=False),
    sa.Column('disposition', sa.String(length=16), nullable=False),
    sa.CheckConstraint("criticality IN ('low', 'medium', 'high', 'critical')", name=op.f('ck_claims_criticality')),
    sa.CheckConstraint("disposition IN ('unresolved', 'supported', 'contradicted', 'opinion')", name=op.f('ck_claims_disposition')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_claims_public_id_format')),
    sa.CheckConstraint('length(statement) BETWEEN 1 AND 1000', name=op.f('ck_claims_statement_length')),
    sa.CheckConstraint('ordinal >= 1', name=op.f('ck_claims_ordinal_positive')),
    sa.ForeignKeyConstraint(['package_version_id'], ['research_package_versions.id'], name=op.f('fk_claims_package_version_id_research_package_versions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_claims')),
    sa.UniqueConstraint('package_version_id', 'ordinal', name=op.f('uq_claims_package_version_id_ordinal')),
    sa.UniqueConstraint('public_id', name=op.f('uq_claims_public_id'))
    )
    op.create_table('content_plan_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('package_version_id', sa.Integer(), nullable=False),
    sa.Column('format', sa.String(length=16), nullable=False),
    sa.Column('angle', sa.String(length=500), nullable=False),
    sa.Column('hook', sa.String(length=500), nullable=True),
    sa.Column('audience_promise', sa.String(length=500), nullable=True),
    sa.Column('outline', sa.Text(), nullable=False),
    sa.Column('content_sha256', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("format IN ('short', 'long_form')", name=op.f('ck_content_plan_versions_format')),
    sa.CheckConstraint("length(content_sha256) = 64 AND content_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_content_plan_versions_content_sha256_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_content_plan_versions_public_id_format')),
    sa.CheckConstraint('audience_promise IS NULL OR length(audience_promise) BETWEEN 1 AND 500', name=op.f('ck_content_plan_versions_audience_promise_length')),
    sa.CheckConstraint('hook IS NULL OR length(hook) BETWEEN 1 AND 500', name=op.f('ck_content_plan_versions_hook_length')),
    sa.CheckConstraint('length(angle) BETWEEN 1 AND 500', name=op.f('ck_content_plan_versions_angle_length')),
    sa.CheckConstraint('length(outline) BETWEEN 1 AND 20000', name=op.f('ck_content_plan_versions_outline_length')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_content_plan_versions_version_positive')),
    sa.ForeignKeyConstraint(['package_version_id'], ['research_package_versions.id'], name=op.f('fk_content_plan_versions_package_version_id_research_package_versions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['plan_id'], ['content_plans.id'], name=op.f('fk_content_plan_versions_plan_id_content_plans'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_content_plan_versions')),
    sa.UniqueConstraint('plan_id', 'version', name=op.f('uq_content_plan_versions_plan_id_version')),
    sa.UniqueConstraint('public_id', name=op.f('uq_content_plan_versions_public_id'))
    )
    op.create_index(op.f('ix_content_plan_versions_package_version_id'), 'content_plan_versions', ['package_version_id'], unique=False)

    op.create_table('approvals',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('package_version_id', sa.Integer(), nullable=True),
    sa.Column('plan_version_id', sa.Integer(), nullable=True),
    sa.Column('decision', sa.String(length=16), nullable=False),
    sa.Column('target_sha256', sa.String(length=64), nullable=False),
    sa.Column('reviewer', sa.String(length=32), nullable=False),
    sa.Column('note', sa.String(length=1000), nullable=True),
    sa.Column('decided_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("decision IN ('approved', 'rejected')", name=op.f('ck_approvals_decision')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_approvals_public_id_format')),
    sa.CheckConstraint("length(target_sha256) = 64 AND target_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_approvals_target_sha256_format')),
    sa.CheckConstraint("reviewer IN ('local_user')", name=op.f('ck_approvals_reviewer')),
    sa.CheckConstraint('(package_version_id IS NULL) <> (plan_version_id IS NULL)', name=op.f('ck_approvals_exactly_one_target')),
    sa.CheckConstraint('note IS NULL OR length(note) BETWEEN 1 AND 1000', name=op.f('ck_approvals_note_length')),
    sa.ForeignKeyConstraint(['package_version_id'], ['research_package_versions.id'], name=op.f('fk_approvals_package_version_id_research_package_versions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['plan_version_id'], ['content_plan_versions.id'], name=op.f('fk_approvals_plan_version_id_content_plan_versions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approvals')),
    sa.UniqueConstraint('public_id', name=op.f('uq_approvals_public_id'))
    )
    op.create_index(op.f('ix_approvals_package_version_id_decided_at'), 'approvals', ['package_version_id', 'decided_at'], unique=False)
    op.create_index(op.f('ix_approvals_plan_version_id_decided_at'), 'approvals', ['plan_version_id', 'decided_at'], unique=False)

    op.create_table('claim_evidence',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('claim_id', sa.Integer(), nullable=False),
    sa.Column('snapshot_id', sa.Integer(), nullable=False),
    sa.Column('ordinal', sa.Integer(), nullable=False),
    sa.Column('relation', sa.String(length=16), nullable=False),
    sa.Column('locator_type', sa.String(length=16), nullable=False),
    sa.Column('locator', sa.String(length=2000), nullable=False),
    sa.Column('excerpt_sha256', sa.String(length=64), nullable=True),
    sa.Column('snapshot_sha256', sa.String(length=64), nullable=False),
    sa.CheckConstraint("excerpt_sha256 IS NULL OR (length(excerpt_sha256) = 64 AND excerpt_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]')", name=op.f('ck_claim_evidence_excerpt_sha256_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_claim_evidence_public_id_format')),
    sa.CheckConstraint("length(snapshot_sha256) = 64 AND snapshot_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_claim_evidence_snapshot_sha256_format')),
    sa.CheckConstraint("locator_type IN ('text_quote', 'char_range', 'page', 'section')", name=op.f('ck_claim_evidence_locator_type')),
    sa.CheckConstraint("relation IN ('supports', 'contradicts', 'context')", name=op.f('ck_claim_evidence_relation')),
    sa.CheckConstraint('length(locator) BETWEEN 1 AND 2000', name=op.f('ck_claim_evidence_locator_length')),
    sa.CheckConstraint('ordinal >= 1', name=op.f('ck_claim_evidence_ordinal_positive')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_claim_evidence_claim_id_claims'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['snapshot_id'], ['source_snapshots.id'], name=op.f('fk_claim_evidence_snapshot_id_source_snapshots'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_claim_evidence')),
    sa.UniqueConstraint('claim_id', 'ordinal', name=op.f('uq_claim_evidence_claim_id_ordinal')),
    sa.UniqueConstraint('public_id', name=op.f('uq_claim_evidence_public_id'))
    )
    op.create_index(op.f('ix_claim_evidence_snapshot_id'), 'claim_evidence', ['snapshot_id'], unique=False)
    for statement in TRIGGERS.values():
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    bind = op.get_bind()
    rows = {table: bind.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one() for table in NEW_TABLES}
    kept = {table: count for table, count in rows.items() if count}
    if kept:
        raise RuntimeError(
            f"cannot downgrade below 0007: research rows exist {kept}; dropping them would destroy evidence and "
            "approvals. Restore the pre-upgrade backup instead.")
    for name in TRIGGERS:
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(op.f('ix_claim_evidence_snapshot_id'), table_name='claim_evidence')

    op.drop_table('claim_evidence')
    op.drop_index(op.f('ix_approvals_plan_version_id_decided_at'), table_name='approvals')
    op.drop_index(op.f('ix_approvals_package_version_id_decided_at'), table_name='approvals')

    op.drop_table('approvals')
    op.drop_index(op.f('ix_content_plan_versions_package_version_id'), table_name='content_plan_versions')

    op.drop_table('content_plan_versions')
    op.drop_table('claims')
    op.drop_table('source_snapshots')
    op.drop_table('research_package_versions')
    op.drop_index(op.f('ix_sources_project_id_created_at'), table_name='sources')

    op.drop_table('sources')
    op.drop_index(op.f('ix_research_packages_project_id_created_at'), table_name='research_packages')

    op.drop_table('research_packages')
    op.drop_index(op.f('ix_content_plans_project_id_created_at'), table_name='content_plans')

    op.drop_table('content_plans')
