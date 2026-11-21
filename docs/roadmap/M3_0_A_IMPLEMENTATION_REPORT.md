# M3.0-A — Projects and Legacy Attribution Migration

**Branch:** `feature/m3-foundation`, created from M2 conditional-internal-release commit
`c8c4dc43e4b3f9e999035a5ac18bb47627882990`. M2 status is unchanged: G1 OPEN / NOT VERIFIED, G2 CLOSED, credential
cleanup disabled by default. No M2 ownership, DACL, SecretStore, adapter or security-default code changed.

**Specification used:** `docs/roadmap/M3_ARCHITECTURE_AND_PRODUCT_BLUEPRINT.md` and the Codex M3 implementation
blueprint (§4 project contract and legacy migration, §8 project API, §13 "M3.0 Batch 1"). That blueprint is not
checked into this repository.

## What was added

* **`projects` table** (`app/db/models.py`, migrations `0005` and `0006`).
  * `id` is the immutable internal database key: new projects use a UUID; legacy placeholders keep the exact
    prior `project_id` value. `public_id` is a separate canonical UUID used for API resource addressing and
    pagination. It is derived deterministically from the internal key and is unique and CHECK-constrained.
  * Other columns include `name` (1–200 characters), `status` (`active`/`archived`), `origin`
    (`user`/`legacy_unresolved`), optional `default_format` (`short`/`long_form`) and `default_language`, a
    `version` for optimistic concurrency, `created_at`, `updated_at`, and `archived_at`.
  * CHECK constraints tie `archived_at` to `status`.
* **Foreign keys:** `jobs.project_id` and `ai_usage.project_id` reference `projects.id` with `ON DELETE RESTRICT`.
  There is no cascade anywhere. A new index covers `jobs (project_id, created_at)`.
* **Service** `app/projects/service.py`: create, list (newest first, composite cursor), detail (job and usage
  counts), update (rename and defaults), archive and unarchive. Service/API resource IDs are public UUIDs;
  internal IDs stay in database relationships and are not exposed as identifiers.
  * Every change is a compare-and-set on `version`. A stale version, or an edit to an archived project, is a
    conflict.
  * There is no delete method.
* **API** `app/api/projects.py`, under `/api/v1/projects` with the existing token, Host and Origin protection:
  * `POST /api/v1/projects` creates a project and returns `201`.
  * `GET /api/v1/projects` lists projects, filtered by `status`, `limit` and `cursor`.
  * `GET /api/v1/projects/{public_id}` returns the detail with counts.
  * `PATCH /api/v1/projects/{public_id}` needs `expected_version`; `null` clears an optional default.
  * `POST /api/v1/projects/{public_id}/archive` and `/unarchive` need `expected_version`.
  * The response field `id` and composite pagination cursor contain the public UUID. Raw internal legacy IDs
    are never accepted as path or cursor identifiers and are not returned by the Projects API. The jobs and AI
    usage APIs still report the internal `project_id` (see "Not in M3.0-A").
  * Errors: `404` unknown project, `409` stale or archived, `422` invalid input.
  * Bodies are strict (`extra="forbid"`). `DELETE` is `405`.

## Legacy attribution (migration 0005)

1. **Preflight, read-only.** The migration refuses to run before any change if:
   * a `projects` table exists;
   * any `jobs.project_id` or `ai_usage.project_id` value is not stored as text (for example a BLOB, which
     cannot be kept exactly);
   * `PRAGMA foreign_key_check` already reports violations; or
   * custom triggers are attached to `jobs` or `ai_usage`, which the batch rebuild would otherwise drop.
2. **Placeholders.** The migration takes every distinct non-NULL value from both tables (a value shared by both
   becomes one project) and inserts one `legacy_unresolved` project whose `id` is that exact value, bound as a
   parameter.
   * Nothing is trimmed, re-cased or normalised. Values that differ only by case stay distinct; an empty string
     stays a value.
   * Every placeholder gets the fixed name "Unresolved legacy project"; nothing is inferred.
   * NULL stays NULL (unassigned/system work).
3. **Rebuild.** `jobs` and `ai_usage` are rebuilt in Alembic batch mode to add the foreign keys. `job_steps`,
   `job_logs` and the `retry_of` self-reference are untouched.
4. **Verification in the same transaction.** Any mismatch raises and rolls the revision back. The checks:
   * Both tables hold exactly the same rows, comparing every column with `EXCEPT` both ways against
     pre-migration temporary copies.
   * Dependent row counts are unchanged.
   * Every previous index still exists on the same columns, plus the one new index.
   * The placeholder count equals the number of distinct legacy values, and no row is orphaned.
   * Both foreign keys exist with `RESTRICT`.
5. **Job folders** (`projects/<project_id or _jobs>/<job id>/`) resolve exactly as before because IDs are
   unchanged. No file is moved or deleted.
6. **Downgrade** refuses while any user-created or modified project exists. Otherwise it drops only untouched
   placeholders, and the attribution values stay in `jobs` and `ai_usage`.

## Public-ID remediation (migration 0006)

Migration `0006` adds a deterministic public UUID for every project while leaving its internal `id`,
`jobs.project_id`, `ai_usage.project_id`, and job folders unchanged. It verifies the pre-existing project
columns, all derived public IDs, and job/usage row counts in the same transaction. The database requires a
unique canonical lowercase UUID public ID. Downgrade refuses if any public ID can no longer be recomputed.

The Projects API uses only public UUIDs in resource paths and pagination cursors. This makes legacy internal
IDs such as empty text, slash-containing values, non-ASCII text, and strings longer than the former path limit
addressable without changing legacy attribution or exposing those internal values. Tests cover listing,
pagination, detail, rename, archive, unarchive, and rejection of raw legacy IDs in paths/cursors.

Migrations `0005` and `0006` perform read-only preflight checks for custom triggers on every table they rebuild
(`jobs`, `ai_usage`, and `projects`, respectively). The application defines no such triggers; custom triggers
on these application-managed tables are unsupported. If found, the migration refuses before table changes.

**Migration environment change** (`app/db/migrations/env.py`):

* All pending revisions now run in **one** transaction (`transactional_ddl=True`). Alembic's SQLite default
  committed after each revision.
* Foreign keys are switched off for the run, following SQLite's documented table-rebuild procedure, because
  `jobs` is referenced by other tables. A full `PRAGMA foreign_key_check` runs before commit; any violation rolls
  everything back.
* `python -m app db upgrade` still writes and verifies a backup first.

## Tests

* `tests/test_projects_migration.py` (updated migration coverage):
  * Fresh and empty databases.
  * An M2 database without attribution: no placeholders are created and NULL is preserved.
  * Legacy IDs only in `jobs`, only in `ai_usage`, and shared between them.
  * Unusual non-UUID IDs (spaces, case-only differences, padding, `/` and non-ASCII, numeric text, full width,
    quotes, empty string), checked byte for byte.
  * Unchanged job folders and step files.
  * Indexes, unique and CHECK constraints, and the `retry_of` foreign key after the rebuild.
  * RESTRICT on delete and id change, and orphan rejection.
  * A BLOB value stops the migration before any change, with a verified backup at 0004.
  * Pre-existing foreign key violations are refused, both by the backup and by the migration.
  * A simulated lossy rebuild is detected and fully rolled back.
  * Restoring the backup and upgrading again is deterministic.
  * The downgrade guard.
  * Custom triggers on `jobs` and `ai_usage` are detected before migration and left unchanged.
* `tests/test_project_public_ids.py`:
  * Deterministic unique public IDs, SQL format/uniqueness constraints, full legacy attribution preservation,
    unchanged job folders, deterministic backup restore/replay, downgrade protection, and custom-trigger
    preflight on `projects`.
  * All legacy ID edge cases are reachable through the public-ID API, and raw IDs never appear in API results
    or cursors.
* `tests/test_projects_api.py` (updated API coverage):
  * UUID creation, name trimming and limits, strict bodies, `404` and the auth guard.
  * Paging without gaps, including projects created in the same instant, and status filters.
  * Optimistic concurrency and clearing defaults.
  * The archive and unarchive lifecycle and read-only archived projects.
  * No delete route or method.
  * Legacy placeholders: reachable, renamable without losing their origin, and counted.
  * Job foreign keys, no network and no queued jobs, and strict OpenAPI schemas.
* `tests/ai/test_gateway.py`: usage attributed to an unknown project fails closed before any provider request
  (the adapter is never called and no ledger row is written).
* Updated M2 expectations: schema head is now `0006`; backup row counts include `projects`; `ai_usage.project_id`
  is a restrictive foreign key; and project inserts include a public UUID.

**Results:**

* The original M3.0-A full check at schema `0005` is historical and is superseded by the remediation verification
  recorded below.
* The opt-in Windows credential tests were rerun after the remediation: 14 passed, 1 skipped (the G1 evidence
  test). G1 remains open and unverified.

**Public-ID / trigger-remediation verification:**

* Focused tests: 44 passed (`test_project_public_ids.py` 16, `test_projects_api.py` 14,
  `test_projects_migration.py` 14).
* Full `scripts/check.ps1`: all checks passed. Backend 883 passed, 21 skipped; API contract current; type
  check and lint clean; frontend 58 passed.
* Not accepted yet: the remediation awaits Codex's independent review.

## Not in M3.0-A

* There is no project UI. The generated frontend types include the new endpoints.
* Archive does not yet block new jobs, because no project-scoped job type exists. Enforce it in the batch that
  first enqueues project work.
* Internal legacy IDs remain unchanged for database relationships and job-folder attribution. Each project has
  a separate deterministic public UUID used in API paths and pagination; legacy IDs are not exposed as path
  identifiers or in API responses/cursors.
* Migration preflight refuses to rebuild tables when unsupported custom triggers are attached to `jobs`,
  `ai_usage`, or `projects`; the application itself defines none.
* Job and AI usage responses still report the internal `project_id`, which is not the public project `id`.
  Mapping them in the API is left for the batch that adds project-scoped jobs or the project UI.
* Legacy IDs containing characters Windows forbids in folder names (such as `"`) or longer than 255
  characters cannot become job folders on Windows. This was already true before 0005/0006; `job_directory`
  is unchanged.
* There is no restore command. Restore is the existing manual copy of a verified backup.
* Project AI profiles, sources and research packages come later. No AI provider calls are made.
