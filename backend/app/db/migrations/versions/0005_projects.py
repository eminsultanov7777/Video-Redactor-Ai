"""projects table; legacy ``project_id`` attribution becomes restrictive foreign keys (M3.0-A)

``jobs.project_id`` and ``ai_usage.project_id`` existed since M1/M2 without a
projects table. This revision:

1. **Preflight (read-only).** Refuses to run, before any change, if a legacy
   value is not stored as text (it could not be preserved exactly), if the
   database already has foreign key violations, if a ``projects`` table
   already exists, if any trigger is attached to ``jobs`` or ``ai_usage``
   (a batch rebuild would drop it; custom triggers are unsupported), or if an
   index on those tables uses an expression or cannot be read and parsed.
2. Creates ``projects``.
3. Creates one ``legacy_unresolved`` placeholder project per distinct non-NULL
   legacy value found in either table. The placeholder's ID **is** that exact
   value (bound as a parameter, never normalised, trimmed or re-cased), so every
   job and usage row keeps its attribution unchanged, and job folders
   ``projects/<project_id>/<job_id>/`` still resolve without moving any file.
   The name is a fixed label; nothing is inferred. NULL stays NULL
   (unassigned/system work).
4. Rebuilds ``jobs`` and ``ai_usage`` in batch mode to add
   ``FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE RESTRICT``
   (no cascade) and an index on ``jobs (project_id, created_at)``.
5. **Verifies** inside the same transaction that both tables hold exactly the
   same rows as before (every column, compared with ``EXCEPT`` both ways), that
   dependent tables kept their row counts, that every previous index still
   exists with the same definition (UNIQUE, partial clause, columns or
   expressions, sort order and collation), and that every legacy value maps to exactly one
   placeholder. Any mismatch raises, which rolls the whole revision back.

The migration environment turns foreign keys off for the rebuild and runs a
full ``PRAGMA foreign_key_check`` before commit (SQLite's documented procedure).
``python -m app db upgrade`` writes and verifies a backup before running it.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-21
"""

from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

LEGACY_NAME = "Unresolved legacy project"
ATTRIBUTED_TABLES = ("jobs", "ai_usage")
#: Tables whose rows reference ``jobs``; the rebuild must leave them untouched.
DEPENDENT_TABLES = ("job_steps", "job_logs")
NEW_INDEXES = {("jobs", "ix_jobs_project_id_created_at")}
UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class LegacyAttributionError(RuntimeError):
    """Legacy attribution cannot be preserved exactly; nothing was changed."""


def _scalar(sql: str, **params: object) -> int:
    return op.get_bind().execute(sa.text(sql), params).scalar_one()


#: (name, unique, partial, normalised WHERE predicate, normalised expression column list, key parts)
IndexSignature = tuple[str, int, int, str | None, str | None, tuple[tuple[str, int, str], ...]]

_CLOSING_QUOTE = {"'": "'", '"': '"', "`": "`", "[": "]"}
#: Characters around which whitespace carries no meaning in SQL and is dropped by normalisation.
_TIGHT_PUNCTUATION = set("=<>!(),+-*/|%&~")


def _split_index_sql(sql: str) -> tuple[str, str]:
    """Split ``CREATE [UNIQUE] INDEX name ON table (columns) [WHERE ...]`` into (columns, tail).

    Quoted identifiers and string literals (including doubled quotes) and nested parentheses are honoured,
    so parentheses or the word WHERE inside a literal or a name never end the column list early.
    """
    quote: str | None = None
    depth, start, index = 0, None, 0
    while index < len(sql):
        char = sql[index]
        if quote is not None:
            if char == _CLOSING_QUOTE[quote]:
                if quote != "[" and index + 1 < len(sql) and sql[index + 1] == char:
                    index += 2  # doubled quote inside a literal or identifier
                    continue
                quote = None
        elif char in _CLOSING_QUOTE:
            quote = char
        elif char == "(":
            if depth == 0 and start is None:
                start = index
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0 and start is not None:
                return sql[start + 1:index], sql[index + 1:]
        index += 1
    raise LegacyAttributionError("an index definition could not be parsed; no change was made")


def _normalise_sql(text: str) -> str:
    """Collapse whitespace outside literals and quoted names; literal content is kept byte for byte."""
    out: list[str] = []
    quote: str | None = None
    pending_space = False
    index = 0
    while index < len(text):
        char = text[index]
        if quote is not None:
            out.append(char)
            if char == _CLOSING_QUOTE[quote]:
                if quote != "[" and index + 1 < len(text) and text[index + 1] == char:
                    out.append(char)
                    index += 2
                    continue
                quote = None
        elif char.isspace():
            pending_space = True
        else:
            if pending_space and out and out[-1] not in _TIGHT_PUNCTUATION and char not in _TIGHT_PUNCTUATION:
                out.append(" ")
            pending_space = False
            out.append(char)
            if char in _CLOSING_QUOTE:
                quote = char
        index += 1
    return "".join(out)


def _where_clause(sql: str | None) -> str | None:
    """The normalised partial-index predicate of a CREATE INDEX statement, or None for a full index."""
    if not sql:
        return None
    _columns_text, tail = _split_index_sql(sql)
    tail = tail.strip()
    if not tail:
        return None
    keyword, rest = tail[:5], tail[5:]
    if keyword.upper() != "WHERE" or (rest and not (rest[0].isspace() or rest[0] == "(")):
        raise LegacyAttributionError("an index definition has unexpected trailing text; no change was made")
    predicate = _normalise_sql(rest).strip()
    if not predicate:
        raise LegacyAttributionError("a partial index has an empty predicate; no change was made")
    return predicate


def _index_signature(name: str, unique: int, partial: int, sql: str | None,
                     xinfo: list[tuple]) -> IndexSignature:
    """Pure comparison key for one index (``xinfo`` are its ``PRAGMA index_xinfo`` rows)."""
    key_rows = [row for row in xinfo if int(row[5]) == 1]
    if not key_rows:
        raise LegacyAttributionError(f"index '{name}' has no key columns; no change was made")
    parts = tuple(("<expr>" if int(row[1]) == -2 else str(row[2]), int(row[3]), str(row[4]).upper())
                  for row in key_rows)
    has_expression = any(int(row[1]) == -2 for row in key_rows)
    if has_expression and not sql:
        raise LegacyAttributionError(f"expression index '{name}' has no SQL definition; no change was made")
    expression = _normalise_sql(_split_index_sql(sql)[0]).strip() if has_expression and sql else None
    where = _where_clause(sql)
    if bool(partial) != (where is not None):
        raise LegacyAttributionError(f"index '{name}' partial metadata is inconsistent; no change was made")
    if name.startswith("sqlite_autoindex_"):  # automatic PK/UNIQUE indexes are renamed freely by a rebuild
        name = "<auto:" + ",".join(part[0] for part in parts) + ">"
    return name, int(unique), int(partial), where, expression, parts


def _indexes(table: str) -> set[IndexSignature]:
    """Full definition of every index on ``table``, so a rebuild cannot silently change one.

    Compared: name (automatic indexes by their columns), UNIQUE, partial flag and normalised WHERE predicate,
    the normalised expression text of expression indexes, and for each key column its name, sort order and
    collation (``PRAGMA index_xinfo``). Expression indexes are additionally refused by the preflight.
    """
    bind = op.get_bind()
    result: set[IndexSignature] = set()
    for row in bind.exec_driver_sql(f"PRAGMA index_list('{table}')").fetchall():
        name, unique, partial = row[1], int(row[2]), int(row[4])
        quoted = name.replace("'", "''")
        xinfo = [tuple(part) for part in bind.exec_driver_sql(f"PRAGMA index_xinfo('{quoted}')").fetchall()]
        sql = bind.execute(sa.text("SELECT sql FROM sqlite_master WHERE type='index' AND name=:n"),
                           {"n": name}).scalar()
        result.add(_index_signature(name, unique, partial, sql, xinfo))
    return result


def _preflight_indexes() -> None:
    """Read-only: every index on the rebuilt tables must be readable, and none may use an expression."""
    try:
        for table in ATTRIBUTED_TABLES:
            for signature in _indexes(table):
                if signature[4] is not None:
                    raise LegacyAttributionError(
                        f"expression index '{signature[0]}' is attached to {table}; the rebuild cannot "
                        "reproduce expression indexes. No change was made; remove it (after a backup) and "
                        "run the upgrade again.")
    except LegacyAttributionError:
        raise
    except Exception as exc:
        raise LegacyAttributionError(
            "could not inspect indexes on jobs or ai_usage; refusing the rebuild. No change was made.") from exc


def _columns(table: str) -> list[str]:
    return [row[1] for row in op.get_bind().exec_driver_sql(f"PRAGMA table_info('{table}')").fetchall()]


def _preflight() -> list[str]:
    bind = op.get_bind()
    if bind.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'").first():
        raise LegacyAttributionError("a projects table already exists; refusing to guess how to merge it")
    # A batch rebuild drops triggers attached to the rebuilt table. The application defines none;
    # custom triggers on app-managed tables are unsupported, so refuse rather than silently drop one.
    triggers = bind.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name IN ('jobs', 'ai_usage') "
        "ORDER BY name").fetchall()
    if triggers:
        raise LegacyAttributionError(
            f"{len(triggers)} custom trigger(s) are attached to jobs or ai_usage; rebuilding those tables "
            "would drop them. Custom SQLite triggers on application tables are unsupported. No change was "
            "made; remove the trigger(s) (after a backup) and run the upgrade again.")
    for table in ATTRIBUTED_TABLES:
        non_text = _scalar(
            f"SELECT count(*) FROM {table} WHERE project_id IS NOT NULL AND typeof(project_id) <> 'text'")
        if non_text:
            raise LegacyAttributionError(
                f"{non_text} {table} row(s) have a project_id that is not stored as text; it cannot be "
                "preserved exactly as a project ID. No change was made; restore or repair from a backup.")
    if bind.exec_driver_sql("PRAGMA foreign_key_check").first():
        raise LegacyAttributionError(
            "the database already has foreign key violations; refusing to rebuild tables. No change was made.")
    _preflight_indexes()
    rows = bind.exec_driver_sql(
        "SELECT project_id FROM jobs WHERE project_id IS NOT NULL "
        "UNION SELECT project_id FROM ai_usage WHERE project_id IS NOT NULL "
        "ORDER BY 1").fetchall()
    return [row[0] for row in rows]


def _snapshot() -> dict[str, object]:
    bind = op.get_bind()
    snapshot: dict[str, object] = {"columns": {}, "indexes": {}, "counts": {}}
    for table in ATTRIBUTED_TABLES:
        columns = _columns(table)
        snapshot["columns"][table] = columns
        snapshot["indexes"][table] = _indexes(table)
        column_list = ", ".join(f'"{name}"' for name in columns)
        bind.exec_driver_sql(f"CREATE TEMP TABLE m0005_{table} AS SELECT {column_list} FROM main.{table}")
    for table in (*ATTRIBUTED_TABLES, *DEPENDENT_TABLES):
        snapshot["counts"][table] = _scalar(f"SELECT count(*) FROM main.{table}")
    return snapshot


def _verify(snapshot: dict[str, object], legacy: list[str]) -> None:
    bind = op.get_bind()
    problems: list[str] = []
    for table in ATTRIBUTED_TABLES:
        columns = snapshot["columns"][table]
        if _columns(table) != columns:
            problems.append(f"{table}: column list changed")
            continue
        column_list = ", ".join(f'"{name}"' for name in columns)
        missing = _scalar(f"SELECT count(*) FROM (SELECT {column_list} FROM temp.m0005_{table} "
                          f"EXCEPT SELECT {column_list} FROM main.{table})")
        added = _scalar(f"SELECT count(*) FROM (SELECT {column_list} FROM main.{table} "
                        f"EXCEPT SELECT {column_list} FROM temp.m0005_{table})")
        if missing or added:
            problems.append(f"{table}: {missing} row(s) lost or changed, {added} unexpected")
        expected = snapshot["indexes"][table] | {
            (name, 0, 0, None, None, (("project_id", 0, "BINARY"), ("created_at", 0, "BINARY")))
            for t, name in NEW_INDEXES if t == table}
        actual = _indexes(table)
        if actual != expected:
            changed = sorted({signature[0] for signature in actual ^ expected})
            problems.append(
                f"{table}: index definition(s) {changed} would not survive the rebuild exactly (custom indexes "
                "with COLLATE, DESC, expressions or partial clauses cannot be guaranteed)")
    for table, count in snapshot["counts"].items():
        if _scalar(f"SELECT count(*) FROM main.{table}") != count:
            problems.append(f"{table}: row count changed")
    placeholders = _scalar("SELECT count(*) FROM projects WHERE origin = 'legacy_unresolved'")
    if placeholders != len(legacy) or _scalar("SELECT count(*) FROM projects") != len(legacy):
        problems.append("projects: placeholder count does not match the distinct legacy values")
    for table in ATTRIBUTED_TABLES:
        orphans = _scalar(f"SELECT count(*) FROM {table} t WHERE t.project_id IS NOT NULL AND NOT EXISTS "
                          "(SELECT 1 FROM projects p WHERE p.id = t.project_id)")
        if orphans:
            problems.append(f"{table}: {orphans} row(s) reference no project")
    for table in ATTRIBUTED_TABLES:
        foreign_keys = bind.exec_driver_sql(f"PRAGMA foreign_key_list('{table}')").fetchall()
        if not any(row[2] == "projects" and row[3] == "project_id" and row[6] == "RESTRICT" for row in foreign_keys):
            problems.append(f"{table}: restrictive project foreign key missing")
    if problems:
        raise LegacyAttributionError("legacy attribution verification failed; rolled back: " + "; ".join(problems))


def upgrade() -> None:
    legacy = _preflight()
    snapshot = _snapshot()
    op.create_table(
        "projects",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("origin", sa.String(length=24), nullable=False),
        sa.Column("default_format", sa.String(length=16), nullable=True),
        sa.Column("default_language", sa.String(length=35), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.String(length=27), nullable=False),
        sa.Column("updated_at", sa.String(length=27), nullable=False),
        sa.Column("archived_at", sa.String(length=27), nullable=True),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 200", name=op.f("ck_projects_name_length")),
        sa.CheckConstraint("status IN ('active', 'archived')", name=op.f("ck_projects_status")),
        sa.CheckConstraint("origin IN ('user', 'legacy_unresolved')", name=op.f("ck_projects_origin")),
        sa.CheckConstraint("default_format IS NULL OR default_format IN ('short', 'long_form')",
                           name=op.f("ck_projects_default_format")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_projects_version_positive")),
        sa.CheckConstraint("(status = 'archived') = (archived_at IS NOT NULL)",
                           name=op.f("ck_projects_archived_at_consistency")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
    )
    op.create_index(op.f("ix_projects_status_created_at"), "projects", ["status", "created_at"], unique=False)

    now = datetime.now(timezone.utc).strftime(UTC_FORMAT)
    insert = sa.text(
        "INSERT INTO projects (id, name, status, origin, default_format, default_language, version, "
        "created_at, updated_at, archived_at) "
        "VALUES (:id, :name, 'active', 'legacy_unresolved', NULL, NULL, 1, :now, :now, NULL)")
    for value in legacy:
        op.get_bind().execute(insert, {"id": value, "name": LEGACY_NAME, "now": now})

    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.create_foreign_key(
            batch_op.f("fk_jobs_project_id_projects"), "projects", ["project_id"], ["id"], ondelete="RESTRICT")
        batch_op.create_index(batch_op.f("ix_jobs_project_id_created_at"), ["project_id", "created_at"],
                              unique=False)
    with op.batch_alter_table("ai_usage", schema=None) as batch_op:
        batch_op.create_foreign_key(
            batch_op.f("fk_ai_usage_project_id_projects"), "projects", ["project_id"], ["id"], ondelete="RESTRICT")

    _verify(snapshot, legacy)
    for table in ATTRIBUTED_TABLES:
        op.get_bind().exec_driver_sql(f"DROP TABLE temp.m0005_{table}")


def downgrade() -> None:
    # Dropping the table must not lose anything the user created: attribution values stay in
    # jobs/ai_usage, so only untouched legacy placeholders may be discarded.
    kept = _scalar("SELECT count(*) FROM projects WHERE NOT (origin = 'legacy_unresolved' AND version = 1)")
    if kept:
        raise RuntimeError(
            f"cannot downgrade below 0005: {kept} user-created or modified project(s) exist; "
            "restore the pre-upgrade backup instead")
    with op.batch_alter_table("ai_usage", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("fk_ai_usage_project_id_projects"), type_="foreignkey")
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_jobs_project_id_created_at"))
        batch_op.drop_constraint(batch_op.f("fk_jobs_project_id_projects"), type_="foreignkey")
    op.drop_index(op.f("ix_projects_status_created_at"), table_name="projects")
    op.drop_table("projects")
