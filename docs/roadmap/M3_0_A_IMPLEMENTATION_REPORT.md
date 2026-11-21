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
    are never accepted as path or cursor identifiers. Project attribution fields in job and AI usage responses
    are also mapped to public UUIDs; the internal legacy IDs remain only in database relationships and storage.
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

The Projects API uses only public UUIDs in resource paths and pagination cursors. Job and AI usage API
`project_id` attribution fields resolve to the corresponding public UUID, while database foreign keys, legacy
attribution and job folders keep their original internal IDs. This makes legacy internal IDs such as empty text,
slash-containing values, non-ASCII text, and strings longer than the former path limit addressable without
changing stored attribution or exposing those values as API identifiers. Tests cover listing, pagination, detail,
rename, archive, unarchive, raw-ID rejection in paths/cursors, and mapping in job list/detail/cancel/retry,
dashboard, create (NULL attribution), and usage-list responses. Mapping is batched per returned page and does
not change JobQueue, ledger, foreign-key, or folder semantics.

Migrations `0005` and `0006` perform read-only preflight checks for custom triggers on every table they rebuild
(`jobs`, `ai_usage`, and `projects`, respectively). The application defines no such triggers; custom triggers
on these application-managed tables are unsupported. If found, the migration refuses before table changes.
Migration 0006 also permits the known application index on `(status, created_at)` and the primary-key index, but
refuses any other index before changes because SQLite/Alembic batch reflection cannot guarantee its preservation.
It refuses views whose SQL references `projects`, including quoted and `main`-qualified identifiers, rather than
silently dropping or leaving a dependent view invalid.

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
    or cursors. Job and usage API assertions include empty, slash/Unicode, 300-character, and NULL attribution
    plus list/detail/cancel/retry/dashboard and usage listing.
  * 0006 refusal for non-unique and unique expression indexes and quoted/schema-qualified dependent views, with
    schema, project rows, job/usage attribution, and Alembic revision unchanged. The application index survives.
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
* The opt-in Windows credential tests were not rerun as part of this remediation. The prior report recorded
  14 passed and 1 skipped (the G1 evidence test); G1 remains open and unverified.

**Public-ID / trigger-remediation verification:**

* Focused command: `uv run --frozen --extra dev pytest tests/test_projects_api.py tests/test_projects_migration.py
  tests/test_project_public_ids.py tests/test_jobs_api.py tests/ai/test_ai_management.py -q -p no:cacheprovider`:
  115 passed, 1 Starlette deprecation warning.
* `scripts/check.ps1`: all checks passed. Backend 889 passed, 21 skipped, 1 warning; OpenAPI contract current;
  frontend typecheck and lint passed; frontend 58 passed.
* The opt-in Windows Credential Manager/ownership and Job Object tests were skipped under default settings;
  the symlink test was skipped because WinError 1314 denied the required privilege. No real credentials were used.
* OpenAPI was regenerated with `uv run --frozen python -m app openapi --output openapi.json` and
  `npm run gen:api`; the generated frontend types passed the contract check.
* Not accepted yet: the remediation awaits Codex's independent review.

## Index-definition remediation (audit of `e105d13`)

Not accepted yet: this change awaits Codex's independent review.

* **Finding (P2):** migration 0005 verified only index names and column names after rebuilding `jobs` and
  `ai_usage`. Batch mode recreates custom indexes without COLLATE or DESC, so a custom
  `UNIQUE (type COLLATE NOCASE)` index on `jobs` came back as `UNIQUE (type)`, accepting case-insensitive
  duplicates without any error.
* **Fix:** `_indexes` in `0005_projects.py` now records each index's full definition: name (automatic indexes
  by their columns), UNIQUE, partial flag and normalised WHERE clause, and per key column its name
  (`<expr>` for expressions), sort order and collation from `PRAGMA index_xinfo`. Any difference after the
  rebuild fails verification and rolls back the whole revision, naming the index.
* **0006 (P3):** the application index `ix_projects_status_created_at` is accepted only with plain key columns
  (ascending, BINARY collation). A same-named index with COLLATE or DESC is refused before any change.
* **Still supported:** custom plain and full UNIQUE indexes the rebuild reproduces exactly are kept and
  remain enforced. *(Superseded for partial indexes: they are now refused; see "Partial indexes refused".)*
* **Tests:** `test_projects_migration.py` adds 5 tests:
  * A unique NOCASE index and a DESC index, each on `jobs` and on `ai_usage`, stop the upgrade at `0004` with
    `sqlite_master` and data byte-identical and a verified backup (4 tests).
  * Plain UNIQUE custom indexes are kept and still enforced (1 test). *(Its partial-index part was removed
    when partial indexes became unsupported.)*
* `test_project_public_ids.py` adds a test that a modified application index stops 0006 at `0005`.
* **Results:** focused tests 42 passed. `scripts/check.ps1`: all checks passed. Backend 895 passed,
  21 skipped; API contract current; frontend typecheck and lint passed; frontend 58 passed. The opt-in
  Windows tests were not run. G1 remains OPEN / NOT VERIFIED.
* **P3 items from that audit not changed here:** no test exercises the missing-mapping branch of
  `public_ids_for_internal_ids` or the index-inspection error branch of 0006; and the raw-text leak
  assertion is ineffective for the JSON-escaped `quote'and"double` ID (the field-equality checks still
  cover it).

## Final migration fixes (audit of `d697c83`)

*Superseded in part:* the partial-predicate parser and normalisation described below were removed by
"Partial indexes refused", because normalising SQL text was itself unsafe.

* **P2: partial-index predicates (0005).**
  * Cause: the `_where_clause` regex in `0005_projects.py` contained literal ASCII backspace bytes (0x08)
    where `\b` word boundaries were intended. They were introduced by shell escaping in an earlier edit. The
    regex never matched, so every predicate became `None` and `status='running'` compared equal to
    `status='failed'`.
  * Fix: the regex is gone. `_split_index_sql` finds the column list while honouring quoted names, string
    literals (including doubled quotes) and nesting. The text after it must be empty or `WHERE <predicate>`;
    anything else fails closed.
  * Normalisation: `_normalise_sql` collapses whitespace outside literals and quoted names and drops it
    around punctuation. Literal content is kept byte for byte.
  * Signature: `_index_signature` is a pure function of one index's `index_list`/`index_xinfo` rows and SQL.
    The partial flag must agree with the parsed predicate.
* **P2: primary key (0006).** The `projects` primary-key index is accepted only if `index_xinfo` shows exactly
  one key column, `id`, not an expression, ascending, with BINARY collation. A NOCASE or DESC primary key is
  refused before any change, and unreadable metadata fails closed. The application index also must have
  exactly its expected key columns.
* **P3: expression indexes (0005), conservative refusal.** Expression indexes on `jobs` or `ai_usage` are
  refused by a read-only preflight before any change. The signature also carries the normalised expression
  text, so different expressions never compare equal. Unreadable index metadata fails closed.
* **P3: independent UNIQUE enforcement.** `custom_unique (type, id)` was replaced by
  `custom_unique_type (type)`. A distinct job ID with a duplicate type is rejected after the upgrade, and the
  same insert succeeds once that index is dropped, which proves the index is the cause. *(The separate
  partial UNIQUE test was later replaced by refusal tests.)*
* **Tests:** `tests/test_migration_index_signatures.py` (24 tests):
  * The migration sources contain no control characters.
  * `_where_clause` extraction and normalisation, including literals containing `WHERE` and quoted names
    containing parentheses, and fail-closed parsing.
  * `status='running'` and `status='failed'` produce different signatures.
  * COLLATE, DESC and UNIQUE are part of the signature, and different expressions never compare equal.
  * A predicate changed by the rebuild is rolled back with `sqlite_master`, data and revision unchanged.
  * 0005 expression-index refusal before any rebuild, and 0005 metadata-failure refusal.
  * 0006 refusal of a NOCASE primary key (case-insensitive uniqueness still intact afterwards) and a DESC
    primary key, the ordinary primary key upgrading, and 0006 metadata-failure refusal.
* **Commands and results:**
  * Focused: `uv run --frozen --extra dev pytest -q -p no:cacheprovider` over the index, migration,
    public-ID, projects, jobs, AI management, gateway, baseline and release tests: 192 passed.
  * Full backend: `uv run --frozen --extra dev pytest -q -p no:cacheprovider`. Two runs each gave 919 passed,
    21 skipped and 1 failed with a transient SQLite `disk I/O error`: the first in an unidentified test, the
    second in `test_worker_restart.py::test_resumable_job_continues_after_a_crash_without_rerunning_finished_steps`.
    That error comes from opening a connection right after killed worker processes exit. The crash tests
    passed 3 of 3 in isolation, and no worker, job, engine or runtime code changed.
  * `scripts/check.ps1` (backend step `uv run --frozen pytest`; pytest was available in this environment):
    * The first run FAILED on that same crash test (919 passed, 1 failed, 21 skipped). The other steps passed.
    * The second run passed every step: backend 920 passed, 21 skipped; API contract current; frontend
      typecheck and lint passed; frontend 58 passed.
  * The opt-in Windows tests were not run. G1 remains OPEN / NOT VERIFIED.

## Partial indexes refused (audit of `be4c53c`)

Not accepted yet: this change awaits Codex's independent review.

* **Finding (P2):** `_normalise_sql()` dropped whitespace around punctuation. It mapped `status - -1 > 0`
  and `status--1 > 0` to the same text, but SQLite reads the second `--` as a line comment, so a rebuild
  could silently replace one predicate with the other and weaken a UNIQUE partial index. The same
  normalisation could merge other tokens and operators.
* **Policy change, not another normalisation patch:**
  * Migration 0005 no longer supports partial indexes on `jobs` or `ai_usage`; the application defines none.
  * `_preflight_indexes()` reads `PRAGMA index_list`/`index_xinfo` for both tables inside `_preflight()`,
    before `_snapshot()`, table creation or any batch rebuild. It refuses with a `LegacyAttributionError`
    naming the table and index for any index with `partial != 0` ("partial indexes on jobs and ai_usage are
    unsupported by migration 0005") and for any expression index. Unreadable metadata also refuses.
* **Parser removed:** `_split_index_sql`, `_normalise_sql` and `_where_clause` are gone, and index SQL text
  is no longer read or compared.
  * `IndexSignature` is now `(name, unique, key parts)`, where each key part is (column, descending,
    collation).
  * `_index_signature()` raises for a partial index, an expression column or missing key columns, so no
    code path can accept an unsupported index by comparing strings.
  * Supported plain and full UNIQUE indexes are still compared by name, UNIQUE, columns, sort order and
    collation across the rebuild.
* **Tests:** `tests/test_migration_index_signatures.py` was rewritten: 21 tests, of which 17 cover 0005 and 4 are
  the unchanged 0006 primary-key tests.
  * The actual `alembic upgrade` refuses each of these at revision 0004 during preflight:
    * `CREATE UNIQUE INDEX custom_math ON jobs(type) WHERE status - -1 > 0`;
    * `CREATE UNIQUE INDEX custom_comment ON jobs(type) WHERE status--1 > 0`;
    * a partial UNIQUE index on `ai_usage`.
  * For each refusal: no batch operation started (a guard fails the test if one does), `projects` was not
    created, the index SQL is byte-identical, `sqlite_master` and all job and AI usage rows are unchanged,
    and the revision stays `0004`.
  * Expression indexes are refused before any batch operation, and metadata failure refuses.
  * Partial and expression indexes can never produce a signature.
  * The signature records exactly name, UNIQUE, columns, sort order and collation, and COLLATE, DESC,
    UNIQUE and column changes alter it.
  * No predicate parser or normalisation remains, and the migration sources contain no control characters.
* **`tests/test_projects_migration.py`:** the test claiming custom partial UNIQUE indexes survive was removed.
  `custom_unique_type (type)` still survives and stays independently enforced.
* **Commands and results:**
  * Focused: `uv run --frozen --extra dev pytest -q -p no:cacheprovider` over the index, migration,
    public-ID, projects, jobs, AI management, gateway, baseline and release tests: 188 passed.
  * Full backend: `uv run --frozen --extra dev pytest -q -p no:cacheprovider`: 916 passed, 21 skipped.
  * `scripts/check.ps1`, first run: FAILED with 915 passed, 1 failed, 21 skipped. The failing test was
    `tests/test_job_cancellation.py::test_worker_shutdown_waits_for_the_thread_then_hands_the_job_back`;
    the API contract, typecheck, lint and frontend 58 passed. Investigated: a pre-existing M1 race in
    `JobRunner`.
    * `_keep_lease` (`app/jobs/runtime.py:503-507`) checks `handler.done()` and then starts a heartbeat
      write in a thread.
    * If the handler finishes at that moment, the shutdown path's `release_lease` (`:461-462`) runs
      concurrently.
    * `keeper.cancel()` cannot interrupt the in-flight heartbeat thread, so a heartbeat committing after
      the hand-back re-extends the lease. The observed lease was about 2 s ahead, which is the test's
      `lease_seconds=2`.
    * Impact: a gracefully stopped job is recovered only when that lease expires (at most one lease
      period), not at once. No data changes.
    * The test passed 5 of 5 in isolation. No M1 code changed on this branch, so this is left for a
      separate M1 fix.
  * `scripts/check.ps1`, second run: all checks passed. Backend 916 passed, 21 skipped; API contract
    current; frontend typecheck and lint passed; frontend 58 passed.
  * Earlier `disk I/O error` failures in the worker crash tests: each followed a forced
    `taskkill /T /F` of a worker started through the venv `python.exe` launcher.
    * The test helper `cleanup()` waits for the launcher process only, so the next read can race the
      dying interpreter's release of its WAL `-shm` mapping.
    * The harness already tolerates `OperationalError` in `interpreter_pid()` for this reason.
    * This is the most likely mechanism, not proven with SQLite's extended error code. It is unrelated to
      the migrations, and no disk I/O failure occurred in this round's runs.
  * The opt-in Windows tests were not run. G1 remains OPEN / NOT VERIFIED, and credential cleanup stays
    disabled by default.

## Integration status: M1 shutdown lease fix

* **Migration remediation:** the latest migration commit is `19959215` (partial indexes refused in 0005). It
  awaits Codex's independent audit and is not accepted yet. Migrations 0005 and 0006 are unchanged by this
  integration.
* **M1 shutdown race:** fixed by `5cb5db3` on `fix/m1-worker-shutdown-lease-order`, which was cut from
  `19959215`.
  * `JobRunner._execute` now hands the shutdown lease back only after the heartbeat keeper, including any
    heartbeat still in its thread, has stopped.
  * A barrier-controlled regression test holds one heartbeat inside its thread during shutdown. It fails on
    the previous code (`release_lease` ran while the heartbeat was blocked, and the late heartbeat
    re-extended the lease by about 2 s).
* **How it was integrated:** fast-forward of `feature/m3-foundation` from `19959215` to `5cb5db3`, pushed
  without force.
  * No GitHub pull request exists for it: the GitHub CLI was unavailable and no browser session could reach
    GitHub, and the PR the owner reported merging is not in this repository (only `refs/pull/1` exists).
  * The older branch `fix/job-runner-lease-race` (`d996a36`, based on `main`) was not merged.
* **Changed by the integration:** `backend/app/jobs/runtime.py`, `backend/tests/test_job_cancellation.py`
  and `docs/ARCHITECTURE.md` §4. No migration, M2 security, ownership, SecretStore, provider or cleanup
  code changed.
* **Post-merge results on `5cb5db3`:**
  * The in-flight heartbeat regression test: 1 passed.
  * `test_job_cancellation.py`: 5 passed.
  * Queue, recovery and worker lifecycle tests (`test_job_queue`, `test_job_runtime`, `test_job_handlers`,
    `test_worker_restart`, `test_worker_heartbeat`, `test_jobs_api`): 76 passed.
  * M3.0-A migration and public-ID tests: 77 passed.
  * `scripts/check.ps1`, one run: all checks passed. Backend 917 passed, 21 skipped; API contract current;
    frontend typecheck and lint passed; frontend 58 passed.
* **M2:** G1 remains OPEN / NOT VERIFIED, and credential cleanup remains disabled by default. The opt-in
  Windows tests were not run.

## Not in M3.0-A

* There is no project UI. The generated frontend types include the new endpoints.
* Archive does not yet block new jobs, because no project-scoped job type exists. Enforce it in the batch that
  first enqueues project work.
* Internal legacy IDs remain unchanged for database relationships and job-folder attribution. Each project has
  a separate deterministic public UUID used in API paths, pagination, and job/usage `project_id` response
  fields. Legacy IDs are not exposed as API project attribution identifiers or cursors.
* Migration preflight refuses to rebuild tables when unsupported custom triggers are attached to `jobs`,
  `ai_usage`, or `projects`; migration 0006 also refuses unsupported project indexes and dependent views before
  changing the database. The application itself defines none of these custom objects.
* Legacy IDs containing characters Windows forbids in folder names (such as `"`) or longer than 255
  characters cannot become job folders on Windows. This was already true before 0005/0006; `job_directory`
  is unchanged.
* There is no restore command. Restore is the existing manual copy of a verified backup.
* Project AI profiles, sources and research packages come later. No AI provider calls are made.
