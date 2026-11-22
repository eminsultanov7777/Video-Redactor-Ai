"""AI workflow foundation: runs, stage runs, authorizations, extractions, scripts, fact-check reports (M3.1-A)

Specification: ``docs/roadmap/M3_1_IMPLEMENTATION_SPEC.md`` §12.1-§12.2 (spec commit a227596).

**New tables** (internal INTEGER key, public UUID, RESTRICT foreign keys): ``workflow_runs``,
``ai_run_authorizations``, ``workflow_stage_runs``, ``workflow_stage_outputs``, ``snapshot_extractions``,
``scripts``, ``script_versions``, ``script_claim_refs``, ``fact_check_reports``, ``fact_check_findings``. No table
stores a derived state: a run's state and a stage run's status are computed on read.

**Column additions** with ``ALTER TABLE ADD COLUMN`` (constant defaults, no rebuild): ``projects`` gains
``cloud_opt_in_version``, ``cloud_opt_in_at`` and ``confidential`` (NOT NULL DEFAULT 1) with the opt-in consistency
CHECK. **Every existing project becomes confidential**; cloud use is an explicit opt-in. Each CHECK is written on its
own line of the stored column definition, and the definition ends with ``DEFAULT 1 NOT NULL``, so SQLAlchemy's
line-based reflection (used by later batch rebuilds) reads every constraint name and expression exactly.

**Rebuilds** (spec §12.2 lists ``claim_evidence`` and ``approvals``; see the note below for the version tables):

* ``claim_evidence``: the ``extract_quote`` locator type, ``extraction_id``/``extraction_sha256`` and their CHECKs;
* ``approvals``: ``script_version_id`` as a third target (exactly one of three), the fact-check fields and their
  CHECK;
* ``research_package_versions`` and ``content_plan_versions``: ``origin`` (``human`` by default, so every existing
  version is ``human``) and ``created_by_stage_run_id`` (nullable FK, UNIQUE). *Deviation from the spec's "ADD
  COLUMN":* a column added with ``ADD COLUMN`` can carry only a column-level ``REFERENCES`` clause, which SQLite
  reflection reports unnamed and without ``ON DELETE RESTRICT``; the next batch rebuild of the table would then
  silently weaken the foreign key. These two tables are therefore rebuilt with the same discipline, so the foreign
  key is a named, table-level RESTRICT constraint. Uniqueness is a plain UNIQUE index: SQLite UNIQUE indexes already
  admit any number of NULLs, which is the meaning of the spec's "partial index where NOT NULL" without a partial index
  (which rebuild preflights refuse).

Every rebuild follows the 0005/0006 discipline:

1. a read-only preflight, before any change, refuses: unknown or modified triggers on the table, any index other
   than its primary key, UNIQUE constraints and the application's own plain indexes (so partial, expression,
   DESC/COLLATE or custom indexes are refused), views that reference it, and unreadable metadata;
2. the application's immutability triggers (``trg_<table>_no_update``/``_no_delete`` from 0007) are dropped, the
   table is rebuilt in batch mode (foreign keys off, as the migration environment arranges, with a full
   ``foreign_key_check`` before commit), and the triggers are **recreated** with their exact 0007 SQL;
3. verification in the same transaction: every row compared with ``EXCEPT`` both ways on every original column, new
   columns all NULL, the index signatures (name, UNIQUE, key columns, order, collation, partial flag) equal to the
   expected set, and the complete application trigger set (0007 and 0008) present with its exact SQL. Any difference
   raises and the whole migration rolls back.

**Triggers** (``WORKFLOW_TRIGGERS``): extractions, scripts, script versions, claim refs, reports, findings and stage
outputs are immutable; runs, stage runs and authorizations are never deleted; a run changes only ``version`` (by
exactly one) and ``abandoned_at`` (once); a stage run changes only ``error_category`` (NULL to a value, once); an
authorization follows ``granted → consumed → dispatched`` or ``granted/consumed → revoked`` and its authorized facts
never change.

**Downgrade** refuses while any M3.1 fact exists: a row in a new table, ``extract_quote`` evidence, a script
approval, an ``agent`` version, or a project that is not confidential (its opt-in would be lost). Otherwise it
reverses each change with the same rebuild discipline, recreating the triggers of every table it rebuilds.
Artifact files under ``DATA_ROOT`` are never touched by migrations.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-22
"""

from __future__ import annotations

import re

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


class WorkflowMigrationError(RuntimeError):
    """Migration 0008 cannot run safely; nothing was changed (or everything was rolled back)."""


NEW_TABLES = ("workflow_runs", "ai_run_authorizations", "workflow_stage_runs", "workflow_stage_outputs",
              "snapshot_extractions", "scripts", "script_versions", "script_claim_refs", "fact_check_reports",
              "fact_check_findings")
REBUILT_TABLES = ("claim_evidence", "approvals", "research_package_versions", "content_plan_versions")

# --------------------------------------------------------------------------- triggers

#: Migration 0007's triggers, reproduced byte for byte (the same generator); recreated after every rebuild.
_IMMUTABLE_0007 = ("source_snapshots", "research_package_versions", "claims", "claim_evidence",
                   "content_plan_versions", "approvals", "research_packages", "content_plans")
_SOURCE_PROVENANCE = ("id", "public_id", "project_id", "kind", "title", "url", "source_category", "rights_status",
                      "terms_note", "publisher", "author", "published_on", "origin_policy", "created_at",
                      "admission_idempotency_key", "admission_request_sha256")


def _immutable(table: str) -> dict[str, str]:
    triggers = {}
    for event in ("UPDATE", "DELETE"):
        name = f"trg_{table}_no_{event.lower()}"
        triggers[name] = (f"CREATE TRIGGER {name} BEFORE {event} ON {table} "
                          f"BEGIN SELECT RAISE(ABORT, '{table} rows are immutable'); END")
    return triggers


def _no_delete(table: str, what: str) -> dict[str, str]:
    name = f"trg_{table}_no_delete"
    return {name: f"CREATE TRIGGER {name} BEFORE DELETE ON {table} "
                  f"BEGIN SELECT RAISE(ABORT, '{what} cannot be deleted'); END"}


def _triggers_0007() -> dict[str, str]:
    triggers: dict[str, str] = {}
    for table in _IMMUTABLE_0007:
        triggers.update(_immutable(table))
    triggers["trg_sources_no_delete"] = ("CREATE TRIGGER trg_sources_no_delete BEFORE DELETE ON sources "
                                         "BEGIN SELECT RAISE(ABORT, 'sources cannot be deleted'); END")
    triggers["trg_sources_provenance_immutable"] = (
        f"CREATE TRIGGER trg_sources_provenance_immutable BEFORE UPDATE OF {', '.join(_SOURCE_PROVENANCE)} "
        "ON sources BEGIN SELECT RAISE(ABORT, 'source provenance is immutable'); END")
    return triggers


TRIGGERS_0007 = _triggers_0007()

_RUN_FACTS = ("id", "public_id", "project_id", "topic", "format", "research_package_id", "created_at",
              "idempotency_key", "request_sha256")
_STAGE_RUN_FACTS = ("id", "public_id", "run_id", "stage", "attempt", "job_id", "authorization_id", "agent_spec_id",
                    "agent_spec_version", "agent_spec_sha256", "model_provider_id", "model_id", "input_refs_json",
                    "generate_on_blocking", "idempotency_key", "request_sha256", "created_at")
_AUTHORIZATION_FACTS = ("id", "public_id", "project_id", "run_id", "stage", "model_provider_id", "model_id",
                        "purpose", "privacy_class", "acknowledgement_version", "max_attempts", "cost_status",
                        "price_snapshot_json", "created_at", "expires_at")
_IMMUTABLE_0008 = ("workflow_stage_outputs", "snapshot_extractions", "scripts", "script_versions",
                   "script_claim_refs", "fact_check_reports", "fact_check_findings")


def _workflow_triggers() -> dict[str, str]:
    triggers: dict[str, str] = {}
    for table in _IMMUTABLE_0008:
        triggers.update(_immutable(table))
    triggers.update(_no_delete("workflow_runs", "workflow runs"))
    triggers["trg_workflow_runs_facts_immutable"] = (
        f"CREATE TRIGGER trg_workflow_runs_facts_immutable BEFORE UPDATE OF {', '.join(_RUN_FACTS)} "
        "ON workflow_runs BEGIN SELECT RAISE(ABORT, 'workflow run facts are immutable'); END")
    triggers["trg_workflow_runs_version_step"] = (
        "CREATE TRIGGER trg_workflow_runs_version_step BEFORE UPDATE ON workflow_runs "
        "WHEN NEW.version IS NOT OLD.version + 1 OR OLD.abandoned_at IS NOT NULL "
        "BEGIN SELECT RAISE(ABORT, 'a workflow run changes by one version step and an abandoned run is final'); END")
    triggers.update(_no_delete("workflow_stage_runs", "workflow stage runs"))
    triggers["trg_workflow_stage_runs_facts_immutable"] = (
        f"CREATE TRIGGER trg_workflow_stage_runs_facts_immutable BEFORE UPDATE OF {', '.join(_STAGE_RUN_FACTS)} "
        "ON workflow_stage_runs BEGIN SELECT RAISE(ABORT, 'workflow stage run facts are immutable'); END")
    triggers["trg_workflow_stage_runs_error_category_once"] = (
        "CREATE TRIGGER trg_workflow_stage_runs_error_category_once BEFORE UPDATE OF error_category "
        "ON workflow_stage_runs WHEN OLD.error_category IS NOT NULL OR NEW.error_category IS NULL "
        "BEGIN SELECT RAISE(ABORT, 'error_category is recorded once'); END")
    triggers.update(_no_delete("ai_run_authorizations", "authorizations"))
    triggers["trg_ai_run_authorizations_facts_immutable"] = (
        f"CREATE TRIGGER trg_ai_run_authorizations_facts_immutable BEFORE UPDATE OF "
        f"{', '.join(_AUTHORIZATION_FACTS)} ON ai_run_authorizations "
        "BEGIN SELECT RAISE(ABORT, 'authorized facts are immutable'); END")
    triggers["trg_ai_run_authorizations_transition"] = (
        "CREATE TRIGGER trg_ai_run_authorizations_transition BEFORE UPDATE ON ai_run_authorizations "
        "WHEN NOT ((OLD.status = 'granted' AND NEW.status IN ('consumed', 'revoked')) OR "
        "(OLD.status = 'consumed' AND NEW.status IN ('dispatched', 'revoked'))) OR "
        "(OLD.consumed_by_job_id IS NOT NULL AND (NEW.consumed_by_job_id IS NOT OLD.consumed_by_job_id OR "
        "NEW.consumed_at IS NOT OLD.consumed_at)) "
        "BEGIN SELECT RAISE(ABORT, 'authorization transition not allowed'); END")
    return triggers


WORKFLOW_TRIGGERS = _workflow_triggers()

# --------------------------------------------------------------------------- column additions (raw ADD COLUMN)

_HEX64 = "[0-9a-f]" * 64
CLOUD_OPT_IN_CONSISTENCY = (
    "(confidential = 1 AND cloud_opt_in_version IS NULL AND cloud_opt_in_at IS NULL) OR "
    "(confidential = 0 AND cloud_opt_in_version IS NOT NULL AND cloud_opt_in_at IS NOT NULL)")
_PROJECT_COLUMNS = (
    "ALTER TABLE projects ADD COLUMN cloud_opt_in_version VARCHAR(64)",
    "ALTER TABLE projects ADD COLUMN cloud_opt_in_at VARCHAR(27)",
    "ALTER TABLE projects ADD COLUMN confidential INTEGER\n"
    "\tCONSTRAINT ck_projects_confidential_bool CHECK (confidential IN (0, 1))\n"
    f"\tCONSTRAINT ck_projects_cloud_opt_in_consistency CHECK ({CLOUD_OPT_IN_CONSISTENCY})\n"
    "\tDEFAULT 1 NOT NULL",
)
ADDED_COLUMNS = {
    "research_package_versions": ("origin", "created_by_stage_run_id"),
    "content_plan_versions": ("origin", "created_by_stage_run_id"),
    "projects": ("cloud_opt_in_version", "cloud_opt_in_at", "confidential"),
    "claim_evidence": ("extraction_id", "extraction_sha256"),
    "approvals": ("script_version_id", "fact_check_stage_run_id", "deterministic_report_sha256",
                  "agent_report_sha256", "acknowledged_findings_json"),
}

# --------------------------------------------------------------------------- rebuild definitions

CLAIM_EVIDENCE_COLUMNS = ("id", "public_id", "claim_id", "snapshot_id", "ordinal", "relation", "locator_type",
                          "locator", "excerpt_sha256", "snapshot_sha256")
APPROVAL_COLUMNS = ("id", "public_id", "package_version_id", "plan_version_id", "decision", "target_sha256",
                    "reviewer", "note", "decided_at")
_OLD_LOCATOR_TYPES = "locator_type IN ('text_quote', 'char_range', 'page', 'section')"
_NEW_LOCATOR_TYPES = "locator_type IN ('text_quote', 'char_range', 'page', 'section', 'extract_quote')"
_OLD_EXACTLY_ONE = "(package_version_id IS NULL) <> (plan_version_id IS NULL)"
_NEW_EXACTLY_ONE = ("(package_version_id IS NOT NULL) + (plan_version_id IS NOT NULL) + "
                    "(script_version_id IS NOT NULL) = 1")
APPROVAL_SCRIPT_FIELDS = (
    "(script_version_id IS NULL AND fact_check_stage_run_id IS NULL AND deterministic_report_sha256 IS NULL "
    "AND agent_report_sha256 IS NULL AND acknowledged_findings_json IS NULL) OR "
    "(script_version_id IS NOT NULL AND fact_check_stage_run_id IS NOT NULL AND "
    "deterministic_report_sha256 IS NOT NULL AND agent_report_sha256 IS NOT NULL)")
#: The application's own plain indexes on each rebuilt table (name -> key columns), before 0008.
APPLICATION_INDEXES = {
    "claim_evidence": {"ix_claim_evidence_snapshot_id": ("snapshot_id",)},
    "approvals": {"ix_approvals_package_version_id_decided_at": ("package_version_id", "decided_at"),
                  "ix_approvals_plan_version_id_decided_at": ("plan_version_id", "decided_at")},
    "research_package_versions": {},
    "content_plan_versions": {"ix_content_plan_versions_package_version_id": ("package_version_id",)},
    "projects": {"ix_projects_status_created_at": ("status", "created_at")},
}
INDEXES_ADDED = {
    "claim_evidence": {"ix_claim_evidence_extraction_id": ("extraction_id",)},
    "approvals": {"ix_approvals_script_version_id_decided_at": ("script_version_id", "decided_at")},
    "research_package_versions": {"ix_research_package_versions_created_by_stage_run_id": ("created_by_stage_run_id",)},
    "content_plan_versions": {"ix_content_plan_versions_created_by_stage_run_id": ("created_by_stage_run_id",)},
    "projects": {},
}


def _sha_rule(column: str) -> str:
    return f"{column} IS NULL OR (length({column}) = 64 AND {column} GLOB '{_HEX64}')"


# --------------------------------------------------------------------------- inspection helpers

def _bind():
    return op.get_bind()


def _scalar(sql: str) -> int:
    return _bind().exec_driver_sql(sql).scalar_one()


def _quote(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _columns(table: str) -> list[str]:
    return [row[1] for row in _bind().exec_driver_sql(f"PRAGMA main.table_info({_quote(table)})")]


def _triggers_on(table: str) -> dict[str, str]:
    return {name: sql for name, sql in _bind().exec_driver_sql(
        "SELECT name, sql FROM main.sqlite_master WHERE type = 'trigger' AND tbl_name = ? ORDER BY name", (table,))}


def _expected_triggers(table: str, *, after_upgrade: bool) -> dict[str, str]:
    every = {**TRIGGERS_0007, **(WORKFLOW_TRIGGERS if after_upgrade else {})}
    return {name: sql for name, sql in every.items() if re.search(rf" ON {table} ", sql)}


def index_signatures(table: str) -> set[tuple]:
    """Every index on ``table`` as (key, unique, partial, key parts). ``key`` is the name for created indexes and
    the origin (``pk``/``u``) plus columns for constraint indexes, whose generated names are renumbered by a
    rebuild. Key parts are (column, descending, collation); an expression part has column ``None``."""
    bind = _bind()
    signatures = set()
    for row in bind.exec_driver_sql(f"PRAGMA main.index_list({_quote(table)})").fetchall():
        _seq, name, unique, origin, partial = row[:5]
        parts = tuple((part[2], int(part[3]), str(part[4]).upper())
                      for part in bind.exec_driver_sql(f"PRAGMA main.index_xinfo({_quote(name)})").fetchall()
                      if part[5] == 1)
        key = name if origin == "c" else (origin, tuple(part[0] for part in parts))
        signatures.add((key, int(unique), int(partial), parts))
    return signatures


def _plain(name: str, columns: tuple[str, ...], *, unique: int = 0) -> tuple:
    return (name, unique, 0, tuple((column, 0, "BINARY") for column in columns))


def _view_references(table: str) -> list[str]:
    pattern = re.compile(rf'''(?i)(?<![\w])(?:"{table}"|`{table}`|\[{table}\]|{table})(?![\w])''')
    return [name for name, sql in _bind().exec_driver_sql(
        "SELECT name, sql FROM main.sqlite_master WHERE type = 'view' AND sql IS NOT NULL ORDER BY name")
        if pattern.search(sql)]


def _preflight_rebuild(table: str, *, after_upgrade: bool) -> set[tuple]:
    """Read-only checks before rebuilding ``table``; returns its current index signatures."""
    try:
        found = _triggers_on(table)
        expected = _expected_triggers(table, after_upgrade=after_upgrade)
        if found != expected:
            unknown = sorted(set(found) - set(expected))
            changed = sorted(name for name in set(found) & set(expected) if found[name] != expected[name])
            missing = sorted(set(expected) - set(found))
            raise WorkflowMigrationError(
                f"{table}: triggers differ from the application's (unknown {unknown}, modified {changed}, missing "
                f"{missing}); the rebuild would drop them. No change was made.")
        signatures = index_signatures(table)
        allowed_names = dict(APPLICATION_INDEXES[table])
        if after_upgrade:
            allowed_names.update(INDEXES_ADDED[table])
        for key, unique, partial, parts in signatures:
            plain = all(column is not None and not desc and coll == "BINARY" for column, desc, coll in parts)
            if isinstance(key, tuple):  # primary key or UNIQUE constraint index
                if partial or not plain or not unique:
                    raise WorkflowMigrationError(f"{table}: unsupported constraint index; no change was made")
                continue
            columns = allowed_names.get(key)
            expected_unique = 1 if key in INDEXES_ADDED[table] and table.endswith("_versions") else 0
            if columns is None or partial or not plain or unique != expected_unique \
                    or tuple(part[0] for part in parts) != columns:
                kind = "partial, expression or ordered/collated" if (partial or not plain) else "custom"
                raise WorkflowMigrationError(
                    f"{kind} index {key!r} is attached to {table} and cannot be guaranteed across the 0008 "
                    "table rebuild. No change was made.")
        views = _view_references(table)
        if views:
            raise WorkflowMigrationError(f"view(s) {views} reference {table}; the rebuild cannot keep them valid. "
                                         "No change was made.")
        return signatures
    except WorkflowMigrationError:
        raise
    except Exception as exc:  # unreadable metadata
        raise WorkflowMigrationError(f"could not inspect {table}; refusing the 0008 rebuild. No change was made.") \
            from exc


def _rebuild(table: str, keep: tuple[str, ...], operations, *, before: set[tuple], expected_after: set[tuple],
             triggers: dict[str, str], new_columns: tuple[str, ...] = ()) -> None:  # noqa: ARG001
    """Drop ``table``'s triggers, rebuild it with ``operations(batch_op)``, recreate the triggers, and verify rows
    (``EXCEPT`` both ways over ``keep``), new columns, index signatures and triggers."""
    bind = _bind()
    columns = ", ".join(f'"{name}"' for name in keep)
    temp = f"m0008_{table}"
    bind.exec_driver_sql(f"DROP TABLE IF EXISTS temp.{temp}")
    bind.exec_driver_sql(f"CREATE TEMP TABLE {temp} AS SELECT {columns} FROM main.{table}")
    for name in triggers:
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS main.{name}")
    with op.batch_alter_table(table, schema=None, recreate="always") as batch_op:
        operations(batch_op)
    for statement in triggers.values():
        bind.exec_driver_sql(statement)

    problems: list[str] = []
    lost = _scalar(f"SELECT count(*) FROM (SELECT {columns} FROM temp.{temp} EXCEPT SELECT {columns} FROM main.{table})")
    extra = _scalar(f"SELECT count(*) FROM (SELECT {columns} FROM main.{table} EXCEPT SELECT {columns} FROM temp.{temp})")
    if lost or extra:
        problems.append(f"{lost} row(s) lost or changed, {extra} unexpected")
    if _scalar(f"SELECT count(*) FROM temp.{temp}") != _scalar(f"SELECT count(*) FROM main.{table}"):
        problems.append("row count changed")
    for column in new_columns:
        if _scalar(f'SELECT count(*) FROM main.{table} WHERE "{column}" IS NOT NULL'):
            problems.append(f"new column {column} is not empty")
    after = index_signatures(table)
    if after != expected_after:
        problems.append(f"index signatures differ (missing {sorted(map(str, expected_after - after))}, "
                        f"unexpected {sorted(map(str, after - expected_after))})")
    if _triggers_on(table) != triggers:
        problems.append("triggers were not recreated exactly")
    if problems:
        raise WorkflowMigrationError(f"{table} rebuild verification failed; rolled back: " + "; ".join(problems))
    bind.exec_driver_sql(f"DROP TABLE temp.{temp}")


def _verify_all_triggers(*, after_upgrade: bool) -> None:
    expected = {**TRIGGERS_0007, **(WORKFLOW_TRIGGERS if after_upgrade else {})}
    found = dict(_bind().exec_driver_sql("SELECT name, sql FROM main.sqlite_master WHERE type = 'trigger'").fetchall())
    missing = sorted(name for name in expected if found.get(name) != expected[name])
    leftover = [] if after_upgrade else sorted(name for name in WORKFLOW_TRIGGERS if name in found)
    if missing or leftover:
        raise WorkflowMigrationError(f"application triggers are not intact (missing or changed {missing}, "
                                     f"left over {leftover}); rolled back")


# --------------------------------------------------------------------------- upgrade

def _preflight_upgrade() -> dict[str, set[tuple]]:
    bind = _bind()
    existing = sorted(row[0] for row in bind.exec_driver_sql(
        "SELECT name FROM main.sqlite_master WHERE type = 'table'") if row[0] in NEW_TABLES)
    if existing:
        raise WorkflowMigrationError(f"tables {existing} already exist; refusing to guess how to merge them")
    for table, added in ADDED_COLUMNS.items():
        clash = sorted(set(added) & set(_columns(table)))
        if clash:
            raise WorkflowMigrationError(f"{table} already has column(s) {clash}; refusing to overwrite them")
    return {table: _preflight_rebuild(table, after_upgrade=False) for table in REBUILT_TABLES}


def _create_tables() -> None:
    op.create_table('scripts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('project_id', sa.String(length=40), nullable=False),
    sa.Column('plan_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_scripts_public_id_format')),
    sa.ForeignKeyConstraint(['plan_id'], ['content_plans.id'], name=op.f('fk_scripts_plan_id_content_plans'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_scripts_project_id_projects'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_scripts')),
    sa.UniqueConstraint('public_id', name=op.f('uq_scripts_public_id'))
    )
    op.create_index(op.f('ix_scripts_plan_id'), 'scripts', ['plan_id'], unique=False)
    op.create_index(op.f('ix_scripts_project_id_created_at'), 'scripts', ['project_id', 'created_at'], unique=False)
    op.create_table('workflow_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('project_id', sa.String(length=40), nullable=False),
    sa.Column('topic', sa.String(length=500), nullable=False),
    sa.Column('format', sa.String(length=16), nullable=False),
    sa.Column('research_package_id', sa.Integer(), nullable=False),
    sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.Column('abandoned_at', sa.String(length=27), nullable=True),
    sa.Column('idempotency_key', sa.String(length=128), nullable=True),
    sa.Column('request_sha256', sa.String(length=64), nullable=True),
    sa.CheckConstraint("format IN ('short', 'long_form')", name=op.f('ck_workflow_runs_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_workflow_runs_public_id_format')),
    sa.CheckConstraint("request_sha256 IS NULL OR (length(request_sha256) = 64 AND request_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]')", name=op.f('ck_workflow_runs_request_sha256_format')),
    sa.CheckConstraint('(idempotency_key IS NULL) = (request_sha256 IS NULL)', name=op.f('ck_workflow_runs_idempotency_pair')),
    sa.CheckConstraint('length(topic) BETWEEN 1 AND 500', name=op.f('ck_workflow_runs_topic_length')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_workflow_runs_version_positive')),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_workflow_runs_project_id_projects'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['research_package_id'], ['research_packages.id'], name=op.f('fk_workflow_runs_research_package_id_research_packages'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_runs')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_workflow_runs_idempotency_key')),
    sa.UniqueConstraint('public_id', name=op.f('uq_workflow_runs_public_id')),
    sa.UniqueConstraint('research_package_id', name=op.f('uq_workflow_runs_research_package_id'))
    )
    op.create_index(op.f('ix_workflow_runs_project_id_created_at'), 'workflow_runs', ['project_id', 'created_at'], unique=False)
    op.create_table('ai_run_authorizations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('project_id', sa.String(length=40), nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('stage', sa.String(length=16), nullable=False),
    sa.Column('model_provider_id', sa.String(length=64), nullable=False),
    sa.Column('model_id', sa.String(length=128), nullable=False),
    sa.Column('purpose', sa.String(length=32), nullable=False),
    sa.Column('privacy_class', sa.String(length=32), nullable=False),
    sa.Column('acknowledgement_version', sa.String(length=64), nullable=False),
    sa.Column('max_attempts', sa.Integer(), nullable=False),
    sa.Column('cost_status', sa.String(length=16), nullable=False),
    sa.Column('price_snapshot_json', sa.Text(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.Column('expires_at', sa.String(length=27), nullable=False),
    sa.Column('consumed_by_job_id', sa.String(length=40), nullable=True),
    sa.Column('consumed_at', sa.String(length=27), nullable=True),
    sa.Column('dispatched_at', sa.String(length=27), nullable=True),
    sa.Column('revoked_at', sa.String(length=27), nullable=True),
    sa.Column('revoked_reason', sa.String(length=64), nullable=True),
    sa.CheckConstraint("(cost_status = 'price_snapshot') = (price_snapshot_json IS NOT NULL) AND (price_snapshot_json IS NULL OR json_valid(price_snapshot_json))", name=op.f('ck_ai_run_authorizations_price_snapshot')),
    sa.CheckConstraint("(stage = 'research' AND purpose = 'research_package') OR (stage = 'strategy' AND purpose = 'content_plan') OR (stage = 'script' AND purpose = 'script_draft') OR (stage = 'factcheck' AND purpose = 'fact_check')", name=op.f('ck_ai_run_authorizations_stage_purpose')),
    sa.CheckConstraint("(status = 'dispatched') = (dispatched_at IS NOT NULL)", name=op.f('ck_ai_run_authorizations_dispatched_at_consistency')),
    sa.CheckConstraint("(status = 'revoked') = (revoked_at IS NOT NULL AND revoked_reason IS NOT NULL) AND (revoked_at IS NULL) = (revoked_reason IS NULL)", name=op.f('ck_ai_run_authorizations_revoked_consistency')),
    sa.CheckConstraint("cost_status IN ('unknown', 'price_snapshot')", name=op.f('ck_ai_run_authorizations_cost_status')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_ai_run_authorizations_public_id_format')),
    sa.CheckConstraint("privacy_class IN ('cloud_acknowledged')", name=op.f('ck_ai_run_authorizations_privacy_class')),
    sa.CheckConstraint("stage IN ('research', 'strategy', 'script', 'factcheck')", name=op.f('ck_ai_run_authorizations_stage')),
    sa.CheckConstraint("status = 'revoked' OR (status = 'granted') = (consumed_at IS NULL)", name=op.f('ck_ai_run_authorizations_consumed_consistency')),
    sa.CheckConstraint("status IN ('granted', 'consumed', 'dispatched', 'revoked')", name=op.f('ck_ai_run_authorizations_status')),
    sa.CheckConstraint('(consumed_by_job_id IS NULL) = (consumed_at IS NULL)', name=op.f('ck_ai_run_authorizations_consumed_pair')),
    sa.CheckConstraint('expires_at > created_at', name=op.f('ck_ai_run_authorizations_expiry_after_creation')),
    sa.CheckConstraint('length(acknowledgement_version) BETWEEN 1 AND 64', name=op.f('ck_ai_run_authorizations_acknowledgement_version_length')),
    sa.CheckConstraint('max_attempts = 1', name=op.f('ck_ai_run_authorizations_single_attempt')),
    sa.ForeignKeyConstraint(['consumed_by_job_id'], ['jobs.id'], name=op.f('fk_ai_run_authorizations_consumed_by_job_id_jobs'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.id'], name=op.f('fk_ai_run_authorizations_project_id_projects'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['run_id'], ['workflow_runs.id'], name=op.f('fk_ai_run_authorizations_run_id_workflow_runs'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ai_run_authorizations')),
    sa.UniqueConstraint('public_id', name=op.f('uq_ai_run_authorizations_public_id'))
    )
    op.create_index(op.f('ix_ai_run_authorizations_project_id_status'), 'ai_run_authorizations', ['project_id', 'status'], unique=False)
    op.create_index(op.f('ix_ai_run_authorizations_run_id_created_at'), 'ai_run_authorizations', ['run_id', 'created_at'], unique=False)
    op.create_table('snapshot_extractions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('snapshot_id', sa.Integer(), nullable=False),
    sa.Column('snapshot_sha256', sa.String(length=64), nullable=False),
    sa.Column('extractor', sa.String(length=40), nullable=False),
    sa.Column('artifact_path', sa.String(length=512), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('size_bytes', sa.Integer(), nullable=False),
    sa.Column('truncated', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("artifact_path GLOB 'projects/*' AND artifact_path NOT GLOB '*..*' AND artifact_path NOT GLOB '*\\*' AND length(artifact_path) <= 512", name=op.f('ck_snapshot_extractions_artifact_path_safe')),
    sa.CheckConstraint("length(extractor) BETWEEN 3 AND 40 AND extractor GLOB '[a-z0-9]*/[1-9]*'", name=op.f('ck_snapshot_extractions_extractor_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_snapshot_extractions_public_id_format')),
    sa.CheckConstraint("length(sha256) = 64 AND sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_snapshot_extractions_sha256_format')),
    sa.CheckConstraint("length(snapshot_sha256) = 64 AND snapshot_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_snapshot_extractions_snapshot_sha256_format')),
    sa.CheckConstraint('size_bytes >= 0', name=op.f('ck_snapshot_extractions_size_nonnegative')),
    sa.CheckConstraint('truncated IN (0, 1)', name=op.f('ck_snapshot_extractions_truncated_bool')),
    sa.ForeignKeyConstraint(['snapshot_id'], ['source_snapshots.id'], name=op.f('fk_snapshot_extractions_snapshot_id_source_snapshots'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_snapshot_extractions')),
    sa.UniqueConstraint('artifact_path', name=op.f('uq_snapshot_extractions_artifact_path')),
    sa.UniqueConstraint('public_id', name=op.f('uq_snapshot_extractions_public_id')),
    sa.UniqueConstraint('snapshot_id', 'extractor', name=op.f('uq_snapshot_extractions_snapshot_id_extractor'))
    )
    op.create_table('workflow_stage_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('stage', sa.String(length=16), nullable=False),
    sa.Column('attempt', sa.Integer(), nullable=False),
    sa.Column('job_id', sa.String(length=40), nullable=False),
    sa.Column('authorization_id', sa.Integer(), nullable=False),
    sa.Column('agent_spec_id', sa.String(length=32), nullable=False),
    sa.Column('agent_spec_version', sa.Integer(), nullable=False),
    sa.Column('agent_spec_sha256', sa.String(length=64), nullable=False),
    sa.Column('model_provider_id', sa.String(length=64), nullable=False),
    sa.Column('model_id', sa.String(length=128), nullable=False),
    sa.Column('input_refs_json', sa.Text(), nullable=False),
    sa.Column('generate_on_blocking', sa.Integer(), nullable=True),
    sa.Column('idempotency_key', sa.String(length=128), nullable=True),
    sa.Column('request_sha256', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.Column('error_category', sa.String(length=64), nullable=True),
    sa.CheckConstraint("(stage = 'factcheck') = (generate_on_blocking IS NOT NULL) AND (generate_on_blocking IS NULL OR generate_on_blocking IN (0, 1))", name=op.f('ck_workflow_stage_runs_generate_on_blocking')),
    sa.CheckConstraint("length(agent_spec_sha256) = 64 AND agent_spec_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_workflow_stage_runs_agent_spec_sha256_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_workflow_stage_runs_public_id_format')),
    sa.CheckConstraint("request_sha256 IS NULL OR (length(request_sha256) = 64 AND request_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]')", name=op.f('ck_workflow_stage_runs_request_sha256_format')),
    sa.CheckConstraint("stage IN ('research', 'strategy', 'script', 'factcheck')", name=op.f('ck_workflow_stage_runs_stage')),
    sa.CheckConstraint('(idempotency_key IS NULL) = (request_sha256 IS NULL)', name=op.f('ck_workflow_stage_runs_idempotency_pair')),
    sa.CheckConstraint('agent_spec_version >= 1', name=op.f('ck_workflow_stage_runs_agent_spec_version_positive')),
    sa.CheckConstraint('attempt >= 1', name=op.f('ck_workflow_stage_runs_attempt_positive')),
    sa.CheckConstraint('error_category IS NULL OR length(error_category) BETWEEN 1 AND 64', name=op.f('ck_workflow_stage_runs_error_category_length')),
    sa.CheckConstraint('json_valid(input_refs_json)', name=op.f('ck_workflow_stage_runs_input_refs_json_valid')),
    sa.ForeignKeyConstraint(['authorization_id'], ['ai_run_authorizations.id'], name=op.f('fk_workflow_stage_runs_authorization_id_ai_run_authorizations'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], name=op.f('fk_workflow_stage_runs_job_id_jobs'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['run_id'], ['workflow_runs.id'], name=op.f('fk_workflow_stage_runs_run_id_workflow_runs'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_stage_runs')),
    sa.UniqueConstraint('authorization_id', name=op.f('uq_workflow_stage_runs_authorization_id')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_workflow_stage_runs_idempotency_key')),
    sa.UniqueConstraint('job_id', name=op.f('uq_workflow_stage_runs_job_id')),
    sa.UniqueConstraint('public_id', name=op.f('uq_workflow_stage_runs_public_id')),
    sa.UniqueConstraint('run_id', 'stage', 'attempt', name=op.f('uq_workflow_stage_runs_run_id_stage_attempt'))
    )
    op.create_table('workflow_stage_outputs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('stage_run_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=40), nullable=False),
    sa.Column('output_public_id', sa.String(length=36), nullable=False),
    sa.Column('content_sha256', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("kind IN ('research_package_version', 'content_plan_version', 'script_version', 'fact_check_report.deterministic', 'fact_check_report.agent')", name=op.f('ck_workflow_stage_outputs_kind')),
    sa.CheckConstraint("length(content_sha256) = 64 AND content_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_workflow_stage_outputs_content_sha256_format')),
    sa.CheckConstraint("length(output_public_id) = 36 AND output_public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_workflow_stage_outputs_output_public_id_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_workflow_stage_outputs_public_id_format')),
    sa.ForeignKeyConstraint(['stage_run_id'], ['workflow_stage_runs.id'], name=op.f('fk_workflow_stage_outputs_stage_run_id_workflow_stage_runs'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_stage_outputs')),
    sa.UniqueConstraint('public_id', name=op.f('uq_workflow_stage_outputs_public_id')),
    sa.UniqueConstraint('stage_run_id', 'kind', name=op.f('uq_workflow_stage_outputs_stage_run_id_kind'))
    )
    op.create_table('script_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('script_id', sa.Integer(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('plan_version_id', sa.Integer(), nullable=False),
    sa.Column('format', sa.String(length=16), nullable=False),
    sa.Column('content_sha256', sa.String(length=64), nullable=False),
    sa.Column('artifact_path', sa.String(length=512), nullable=False),
    sa.Column('size_bytes', sa.Integer(), nullable=False),
    sa.Column('word_count', sa.Integer(), nullable=False),
    sa.Column('estimated_seconds', sa.Integer(), nullable=False),
    sa.Column('origin', sa.String(length=8), nullable=False),
    sa.Column('created_by_stage_run_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("(origin = 'agent') = (created_by_stage_run_id IS NOT NULL)", name=op.f('ck_script_versions_origin_stage_run')),
    sa.CheckConstraint("artifact_path GLOB 'projects/*' AND artifact_path NOT GLOB '*..*' AND artifact_path NOT GLOB '*\\*' AND length(artifact_path) <= 512", name=op.f('ck_script_versions_artifact_path_safe')),
    sa.CheckConstraint("format IN ('short', 'long_form')", name=op.f('ck_script_versions_format')),
    sa.CheckConstraint("length(content_sha256) = 64 AND content_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_script_versions_content_sha256_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_script_versions_public_id_format')),
    sa.CheckConstraint("origin IN ('human', 'agent')", name=op.f('ck_script_versions_origin')),
    sa.CheckConstraint('size_bytes >= 1', name=op.f('ck_script_versions_size_positive')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_script_versions_version_positive')),
    sa.CheckConstraint('word_count >= 0 AND estimated_seconds >= 0', name=op.f('ck_script_versions_counts_nonnegative')),
    sa.ForeignKeyConstraint(['created_by_stage_run_id'], ['workflow_stage_runs.id'], name=op.f('fk_script_versions_created_by_stage_run_id_workflow_stage_runs'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['plan_version_id'], ['content_plan_versions.id'], name=op.f('fk_script_versions_plan_version_id_content_plan_versions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['script_id'], ['scripts.id'], name=op.f('fk_script_versions_script_id_scripts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_script_versions')),
    sa.UniqueConstraint('artifact_path', name=op.f('uq_script_versions_artifact_path')),
    sa.UniqueConstraint('created_by_stage_run_id', name=op.f('uq_script_versions_created_by_stage_run_id')),
    sa.UniqueConstraint('public_id', name=op.f('uq_script_versions_public_id')),
    sa.UniqueConstraint('script_id', 'version', name=op.f('uq_script_versions_script_id_version'))
    )
    op.create_index(op.f('ix_script_versions_plan_version_id'), 'script_versions', ['plan_version_id'], unique=False)
    op.create_table('fact_check_reports',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('script_version_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('script_sha256', sa.String(length=64), nullable=False),
    sa.Column('content_sha256', sa.String(length=64), nullable=False),
    sa.Column('created_by_stage_run_id', sa.Integer(), nullable=False),
    sa.Column('blocking_count', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.CheckConstraint("kind IN ('deterministic', 'agent')", name=op.f('ck_fact_check_reports_kind')),
    sa.CheckConstraint("length(content_sha256) = 64 AND content_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_fact_check_reports_content_sha256_format')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_fact_check_reports_public_id_format')),
    sa.CheckConstraint("length(script_sha256) = 64 AND script_sha256 GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_fact_check_reports_script_sha256_format')),
    sa.CheckConstraint('blocking_count >= 0', name=op.f('ck_fact_check_reports_blocking_count_nonnegative')),
    sa.ForeignKeyConstraint(['created_by_stage_run_id'], ['workflow_stage_runs.id'], name=op.f('fk_fact_check_reports_created_by_stage_run_id_workflow_stage_runs'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['script_version_id'], ['script_versions.id'], name=op.f('fk_fact_check_reports_script_version_id_script_versions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fact_check_reports')),
    sa.UniqueConstraint('created_by_stage_run_id', 'kind', name=op.f('uq_fact_check_reports_created_by_stage_run_id_kind')),
    sa.UniqueConstraint('public_id', name=op.f('uq_fact_check_reports_public_id'))
    )
    op.create_index(op.f('ix_fact_check_reports_script_version_id'), 'fact_check_reports', ['script_version_id'], unique=False)
    op.create_table('script_claim_refs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('script_version_id', sa.Integer(), nullable=False),
    sa.Column('scene', sa.Integer(), nullable=False),
    sa.Column('claim_id', sa.Integer(), nullable=False),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_script_claim_refs_public_id_format')),
    sa.CheckConstraint('scene >= 1', name=op.f('ck_script_claim_refs_scene_positive')),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], name=op.f('fk_script_claim_refs_claim_id_claims'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['script_version_id'], ['script_versions.id'], name=op.f('fk_script_claim_refs_script_version_id_script_versions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_script_claim_refs')),
    sa.UniqueConstraint('public_id', name=op.f('uq_script_claim_refs_public_id')),
    sa.UniqueConstraint('script_version_id', 'scene', 'claim_id', name=op.f('uq_script_claim_refs_script_version_id_scene_claim_id'))
    )
    op.create_index(op.f('ix_script_claim_refs_claim_id'), 'script_claim_refs', ['claim_id'], unique=False)
    op.create_table('fact_check_findings',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('public_id', sa.String(length=36), nullable=False),
    sa.Column('report_id', sa.Integer(), nullable=False),
    sa.Column('ordinal', sa.Integer(), nullable=False),
    sa.Column('origin', sa.String(length=16), nullable=False),
    sa.Column('code', sa.String(length=64), nullable=True),
    sa.Column('scene', sa.Integer(), nullable=True),
    sa.Column('sentence', sa.String(length=2000), nullable=True),
    sa.Column('assessment', sa.String(length=16), nullable=True),
    sa.Column('claim_refs_json', sa.Text(), server_default=sa.text("'[]'"), nullable=False),
    sa.Column('quote', sa.String(length=2000), nullable=True),
    sa.Column('snapshot_id', sa.Integer(), nullable=True),
    sa.Column('extraction_id', sa.Integer(), nullable=True),
    sa.Column('note', sa.String(length=1000), nullable=True),
    sa.Column('blocking', sa.Integer(), nullable=False),
    sa.CheckConstraint("(origin = 'deterministic') = (code IS NOT NULL) AND (origin = 'agent') = (assessment IS NOT NULL)", name=op.f('ck_fact_check_findings_origin_fields')),
    sa.CheckConstraint("assessment IS NULL OR assessment IN ('supported', 'contradicted', 'unsupported', 'speculation')", name=op.f('ck_fact_check_findings_assessment')),
    sa.CheckConstraint("length(public_id) = 36 AND public_id GLOB '[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'", name=op.f('ck_fact_check_findings_public_id_format')),
    sa.CheckConstraint("origin IN ('deterministic', 'agent')", name=op.f('ck_fact_check_findings_origin')),
    sa.CheckConstraint('blocking IN (0, 1)', name=op.f('ck_fact_check_findings_blocking_bool')),
    sa.CheckConstraint('code IS NULL OR length(code) BETWEEN 1 AND 64', name=op.f('ck_fact_check_findings_code_length')),
    sa.CheckConstraint('json_valid(claim_refs_json)', name=op.f('ck_fact_check_findings_claim_refs_json_valid')),
    sa.CheckConstraint('note IS NULL OR length(note) BETWEEN 1 AND 1000', name=op.f('ck_fact_check_findings_note_length')),
    sa.CheckConstraint('ordinal >= 1', name=op.f('ck_fact_check_findings_ordinal_positive')),
    sa.CheckConstraint('quote IS NULL OR length(quote) BETWEEN 1 AND 2000', name=op.f('ck_fact_check_findings_quote_length')),
    sa.CheckConstraint('scene IS NULL OR scene >= 1', name=op.f('ck_fact_check_findings_scene_positive')),
    sa.CheckConstraint('sentence IS NULL OR length(sentence) BETWEEN 1 AND 2000', name=op.f('ck_fact_check_findings_sentence_length')),
    sa.ForeignKeyConstraint(['extraction_id'], ['snapshot_extractions.id'], name=op.f('fk_fact_check_findings_extraction_id_snapshot_extractions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['report_id'], ['fact_check_reports.id'], name=op.f('fk_fact_check_findings_report_id_fact_check_reports'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['snapshot_id'], ['source_snapshots.id'], name=op.f('fk_fact_check_findings_snapshot_id_source_snapshots'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fact_check_findings')),
    sa.UniqueConstraint('public_id', name=op.f('uq_fact_check_findings_public_id')),
    sa.UniqueConstraint('report_id', 'ordinal', name=op.f('uq_fact_check_findings_report_id_ordinal'))
    )


def _claim_evidence_upgrade(batch_op) -> None:
    batch_op.drop_constraint(batch_op.f("ck_claim_evidence_locator_type"), type_="check")
    batch_op.add_column(sa.Column("extraction_id", sa.Integer(), nullable=True))
    batch_op.add_column(sa.Column("extraction_sha256", sa.String(length=64), nullable=True))
    batch_op.create_check_constraint(batch_op.f("ck_claim_evidence_locator_type"), _NEW_LOCATOR_TYPES)
    batch_op.create_check_constraint(batch_op.f("ck_claim_evidence_extraction_sha256_format"),
                                     _sha_rule("extraction_sha256"))
    batch_op.create_check_constraint(
        batch_op.f("ck_claim_evidence_extract_quote_fields"),
        "(locator_type = 'extract_quote') = (extraction_id IS NOT NULL AND extraction_sha256 IS NOT NULL)")
    batch_op.create_check_constraint(batch_op.f("ck_claim_evidence_extraction_pair"),
                                     "(extraction_id IS NULL) = (extraction_sha256 IS NULL)")
    batch_op.create_foreign_key(batch_op.f("fk_claim_evidence_extraction_id_snapshot_extractions"),
                                "snapshot_extractions", ["extraction_id"], ["id"], ondelete="RESTRICT")
    batch_op.create_index(batch_op.f("ix_claim_evidence_extraction_id"), ["extraction_id"], unique=False)


def _approvals_upgrade(batch_op) -> None:
    batch_op.drop_constraint(batch_op.f("ck_approvals_exactly_one_target"), type_="check")
    batch_op.add_column(sa.Column("script_version_id", sa.Integer(), nullable=True))
    batch_op.add_column(sa.Column("fact_check_stage_run_id", sa.Integer(), nullable=True))
    batch_op.add_column(sa.Column("deterministic_report_sha256", sa.String(length=64), nullable=True))
    batch_op.add_column(sa.Column("agent_report_sha256", sa.String(length=64), nullable=True))
    batch_op.add_column(sa.Column("acknowledged_findings_json", sa.Text(), nullable=True))
    batch_op.create_check_constraint(batch_op.f("ck_approvals_exactly_one_target"), _NEW_EXACTLY_ONE)
    batch_op.create_check_constraint(batch_op.f("ck_approvals_script_fields"), APPROVAL_SCRIPT_FIELDS)
    batch_op.create_check_constraint(batch_op.f("ck_approvals_deterministic_report_sha256_format"),
                                     _sha_rule("deterministic_report_sha256"))
    batch_op.create_check_constraint(batch_op.f("ck_approvals_agent_report_sha256_format"),
                                     _sha_rule("agent_report_sha256"))
    batch_op.create_check_constraint(
        batch_op.f("ck_approvals_acknowledged_findings_json_valid"),
        "acknowledged_findings_json IS NULL OR json_valid(acknowledged_findings_json)")
    batch_op.create_foreign_key(batch_op.f("fk_approvals_script_version_id_script_versions"), "script_versions",
                                ["script_version_id"], ["id"], ondelete="RESTRICT")
    batch_op.create_foreign_key(batch_op.f("fk_approvals_fact_check_stage_run_id_workflow_stage_runs"),
                                "workflow_stage_runs", ["fact_check_stage_run_id"], ["id"], ondelete="RESTRICT")
    batch_op.create_index(batch_op.f("ix_approvals_script_version_id_decided_at"),
                          ["script_version_id", "decided_at"], unique=False)


def _origin_upgrade(table: str):
    def operations(batch_op) -> None:
        batch_op.add_column(sa.Column("origin", sa.String(length=8), server_default=sa.text("'human'"),
                                      nullable=False))
        batch_op.add_column(sa.Column("created_by_stage_run_id", sa.Integer(), nullable=True))
        batch_op.create_check_constraint(batch_op.f(f"ck_{table}_origin"), "origin IN ('human', 'agent')")
        batch_op.create_check_constraint(batch_op.f(f"ck_{table}_origin_stage_run"),
                                         "(origin = 'agent') = (created_by_stage_run_id IS NOT NULL)")
        batch_op.create_foreign_key(batch_op.f(f"fk_{table}_created_by_stage_run_id_workflow_stage_runs"),
                                    "workflow_stage_runs", ["created_by_stage_run_id"], ["id"], ondelete="RESTRICT")
        batch_op.create_index(batch_op.f(f"ix_{table}_created_by_stage_run_id"), ["created_by_stage_run_id"],
                              unique=True)
    return operations


def upgrade() -> None:
    bind = _bind()
    before = _preflight_upgrade()  # read-only; raises before any change
    _create_tables()
    for statement in _PROJECT_COLUMNS:
        bind.exec_driver_sql(statement)
    if _scalar("SELECT count(*) FROM main.projects WHERE confidential IS NOT 1 OR cloud_opt_in_version IS NOT NULL "
               "OR cloud_opt_in_at IS NOT NULL"):
        raise WorkflowMigrationError("existing projects did not all become confidential; rolled back")

    _rebuild("claim_evidence", CLAIM_EVIDENCE_COLUMNS, _claim_evidence_upgrade, before=before["claim_evidence"],
             expected_after=before["claim_evidence"] | {_plain("ix_claim_evidence_extraction_id", ("extraction_id",))},
             triggers=_expected_triggers("claim_evidence", after_upgrade=True),
             new_columns=ADDED_COLUMNS["claim_evidence"])
    _rebuild("approvals", APPROVAL_COLUMNS, _approvals_upgrade, before=before["approvals"],
             expected_after=before["approvals"] | {_plain("ix_approvals_script_version_id_decided_at",
                                                          ("script_version_id", "decided_at"))},
             triggers=_expected_triggers("approvals", after_upgrade=True), new_columns=ADDED_COLUMNS["approvals"])
    for table in ("research_package_versions", "content_plan_versions"):
        _rebuild(table, tuple(_columns(table)), _origin_upgrade(table), before=before[table],
                 expected_after=before[table] | {_plain(f"ix_{table}_created_by_stage_run_id",
                                                        ("created_by_stage_run_id",), unique=1)},
                 triggers=_expected_triggers(table, after_upgrade=True), new_columns=("created_by_stage_run_id",))
        if _scalar(f"SELECT count(*) FROM main.{table} WHERE origin IS NOT 'human'"):
            raise WorkflowMigrationError(f"existing {table} rows did not all become origin 'human'; rolled back")
    for statement in WORKFLOW_TRIGGERS.values():
        bind.exec_driver_sql(statement)
    _verify_all_triggers(after_upgrade=True)


# --------------------------------------------------------------------------- downgrade

def _m31_facts() -> dict[str, int]:
    facts = {table: _scalar(f"SELECT count(*) FROM main.{table}") for table in NEW_TABLES}
    facts["extract_quote evidence"] = _scalar(
        "SELECT count(*) FROM main.claim_evidence WHERE locator_type = 'extract_quote' OR extraction_id IS NOT NULL")
    facts["script approvals"] = _scalar("SELECT count(*) FROM main.approvals WHERE script_version_id IS NOT NULL "
                                        "OR fact_check_stage_run_id IS NOT NULL")
    facts["agent versions"] = _scalar(
        "SELECT (SELECT count(*) FROM main.research_package_versions WHERE origin <> 'human' OR "
        "created_by_stage_run_id IS NOT NULL) + (SELECT count(*) FROM main.content_plan_versions WHERE "
        "origin <> 'human' OR created_by_stage_run_id IS NOT NULL)")
    facts["cloud-enabled projects"] = _scalar(
        "SELECT count(*) FROM main.projects WHERE confidential <> 1 OR cloud_opt_in_version IS NOT NULL "
        "OR cloud_opt_in_at IS NOT NULL")
    return {name: count for name, count in facts.items() if count}


def _claim_evidence_downgrade(batch_op) -> None:
    batch_op.drop_index(batch_op.f("ix_claim_evidence_extraction_id"))
    batch_op.drop_constraint(batch_op.f("fk_claim_evidence_extraction_id_snapshot_extractions"), type_="foreignkey")
    for name in ("locator_type", "extraction_sha256_format", "extract_quote_fields", "extraction_pair"):
        batch_op.drop_constraint(batch_op.f(f"ck_claim_evidence_{name}"), type_="check")
    batch_op.drop_column("extraction_sha256")
    batch_op.drop_column("extraction_id")
    batch_op.create_check_constraint(batch_op.f("ck_claim_evidence_locator_type"), _OLD_LOCATOR_TYPES)


def _approvals_downgrade(batch_op) -> None:
    batch_op.drop_index(batch_op.f("ix_approvals_script_version_id_decided_at"))
    batch_op.drop_constraint(batch_op.f("fk_approvals_fact_check_stage_run_id_workflow_stage_runs"),
                             type_="foreignkey")
    batch_op.drop_constraint(batch_op.f("fk_approvals_script_version_id_script_versions"), type_="foreignkey")
    for name in ("exactly_one_target", "script_fields", "deterministic_report_sha256_format",
                 "agent_report_sha256_format", "acknowledged_findings_json_valid"):
        batch_op.drop_constraint(batch_op.f(f"ck_approvals_{name}"), type_="check")
    for column in reversed(ADDED_COLUMNS["approvals"]):
        batch_op.drop_column(column)
    batch_op.create_check_constraint(batch_op.f("ck_approvals_exactly_one_target"), _OLD_EXACTLY_ONE)


def _origin_downgrade(table: str):
    def operations(batch_op) -> None:
        batch_op.drop_index(batch_op.f(f"ix_{table}_created_by_stage_run_id"))
        batch_op.drop_constraint(batch_op.f(f"fk_{table}_created_by_stage_run_id_workflow_stage_runs"),
                                 type_="foreignkey")
        for name in ("origin", "origin_stage_run"):
            batch_op.drop_constraint(batch_op.f(f"ck_{table}_{name}"), type_="check")
        batch_op.drop_column("created_by_stage_run_id")
        batch_op.drop_column("origin")
    return operations


def _projects_downgrade(batch_op) -> None:
    for name in ("confidential_bool", "cloud_opt_in_consistency"):
        batch_op.drop_constraint(batch_op.f(f"ck_projects_{name}"), type_="check")
    for column in reversed(ADDED_COLUMNS["projects"]):
        batch_op.drop_column(column)


def _without(signatures: set[tuple], names: dict[str, tuple[str, ...]]) -> set[tuple]:
    return {signature for signature in signatures if signature[0] not in names}


def downgrade() -> None:
    bind = _bind()
    kept = _m31_facts()
    if kept:
        raise WorkflowMigrationError(
            f"cannot downgrade below 0008: M3.1 data exists {kept}; dropping it would destroy workflow records, "
            "decisions or cloud opt-ins. Restore the pre-upgrade backup instead.")
    rebuilt = ("claim_evidence", "approvals", "research_package_versions", "content_plan_versions", "projects")
    before = {table: _preflight_rebuild(table, after_upgrade=True) for table in rebuilt}

    for name in WORKFLOW_TRIGGERS:
        bind.exec_driver_sql(f"DROP TRIGGER IF EXISTS main.{name}")
    _rebuild("approvals", APPROVAL_COLUMNS, _approvals_downgrade, before=before["approvals"],
             expected_after=_without(before["approvals"], INDEXES_ADDED["approvals"]),
             triggers=_expected_triggers("approvals", after_upgrade=False))
    _rebuild("claim_evidence", CLAIM_EVIDENCE_COLUMNS, _claim_evidence_downgrade, before=before["claim_evidence"],
             expected_after=_without(before["claim_evidence"], INDEXES_ADDED["claim_evidence"]),
             triggers=_expected_triggers("claim_evidence", after_upgrade=False))
    for table in ("research_package_versions", "content_plan_versions", "projects"):
        keep = tuple(column for column in _columns(table) if column not in ADDED_COLUMNS[table])
        operations = _projects_downgrade if table == "projects" else _origin_downgrade(table)
        _rebuild(table, keep, operations, before=before[table],
                 expected_after=_without(before[table], INDEXES_ADDED[table]),
                 triggers=_expected_triggers(table, after_upgrade=False))
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
    _verify_all_triggers(after_upgrade=False)
