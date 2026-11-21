# M3.0-B — Source Admission and Immutable Snapshots: Implementation Report

**Branch:** `feature/m3-0-b-source-admission`, from `feature/m3-foundation` at `a48b2270` (which includes the
M1 shutdown fix `5cb5db3`). It has not been audited and is not accepted yet.

**Specification:** `docs/roadmap/M3_0_B_SOURCE_ADMISSION_SPEC.md`. That document records the sources used: the
tracked M3 blueprint, the untracked Codex implementation blueprint, and the owner's bounded MVP. Every assumption
is labelled there.

**Superseded scope:** the owner later issued a broader M3.0-B backend brief (`feature/m3-0-b-backend`). It adds
research packages, claims, content plans and approvals, stores content as artifacts under `DATA_ROOT`, and moves
frontend ownership to Codex. This branch is kept as the completed, verified first slice. It is not the final
M3.0-B design.

## Implemented

* **Admission:** `POST /api/v1/projects/{project_id}/sources` admits a source and its snapshot version 1 in one
  transaction. It needs an active project. Nothing is fetched.
* **Snapshots:**
  * Snapshots store the exact UTF-8 bytes in a BLOB of at most 1,000,000 bytes, with backend-computed SHA-256
    and size.
  * `POST /api/v1/sources/{id}/snapshots` appends version n+1.
  * Integrity verification never repairs anything, and the content endpoint refuses to serve corrupted content.
* **Immutability:** there is no update or delete route and no service code path for either. SQLite triggers
  abort snapshot UPDATE and DELETE, source DELETE, and updates to source provenance.
* **Lifecycle:** source archive and unarchive use compare-and-set. An archived source or project blocks
  captures.
* **Idempotency:** optional keys with request digests; a replay returns `200` and a conflicting reuse returns
  `409`. The same URL never merges sources.
* **Credentials:** metadata and content that look like credentials are refused, and validation errors never echo
  input.
* **Frontend:** `/research` is a project picker with project creation. The project page lists sources and has an
  admit form. The source page shows provenance and snapshot history, with an inspector for integrity and content
  shown as plain text, and a capture form.

## Changed files

* **Backend:**
  * new: `app/research/__init__.py`, `app/research/sources.py`, `app/api/research.py`,
    `app/db/migrations/versions/0007_sources_and_snapshots.py`;
  * changed: `app/db/models.py`, `app/main.py`.
* **Backend tests:**
  * new: `tests/test_research_sources.py` (45), `tests/test_sources_migration.py` (4);
  * updated for the new head `0007` and the new backup row counts: `test_db_baseline.py`, `test_backup.py`,
    `test_projects_migration.py`, `test_project_public_ids.py`, `test_migration_index_signatures.py`. Their
    assertions are unchanged apart from these expectations.
* **Frontend:**
  * new: `src/api/researchQueries.ts`, `src/pages/research/ResearchPage.tsx`,
    `src/pages/research/research.test.tsx` (6);
  * changed: `src/app/App.tsx`, `src/styles.css`, and the generated `src/api/schema.d.ts`.
* **Docs:** new `M3_0_B_SOURCE_ADMISSION_SPEC.md` and this report; changed `docs/ARCHITECTURE.md` (§5b note,
  §5c, milestones).

## Migration 0007

* Adds `sources` and `source_snapshots`, with `RESTRICT` foreign keys to `projects` and `sources`, CHECK
  constraints, unique public IDs, idempotency keys, and a unique `(source_id, version)`.
* Adds four immutability triggers.
* Changes no existing table or row.
* Downgrade refuses while any source exists.

## Results

* `tests/test_research_sources.py` and `tests/test_sources_migration.py`: 49 passed.
* Migration and baseline suites: 102 passed.
* Frontend: 64 passed, including the 6 Research Hub tests. Typecheck and lint are clean.
* `scripts/check.ps1`, one run: all checks passed. Backend 966 passed, 21 skipped; API contract current;
  frontend typecheck and lint passed; frontend 58+6 = 64 passed.
* The opt-in Windows tests were not run. M2 G1 remains OPEN / NOT VERIFIED, and credential cleanup stays
  disabled by default.

## Known limitations and deferred work

* **No fetching:** URL fetching (including allowlisted feeds), file uploads and binary content are not
  implemented.
* **Storage:** content is stored in SQLite, not as `DATA_ROOT` artifacts.
* **Not implemented:** research packages, claims, content plans, approvals, extraction and review states.
* **Request size:** the request body is limited only by the Pydantic field length after the JSON has been
  parsed. No server-wide body-size limit exists (pre-existing).
