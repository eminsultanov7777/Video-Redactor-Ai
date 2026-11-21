# M3.0-B Backend — Implementation Report

**Branch:** `feature/m3-0-b-backend`, from `feature/m3-foundation` at `a48b2270`. It has not been audited and is not
accepted yet. The frontend is owned by Codex and was not touched, apart from the generated contract types
`frontend/src/api/schema.d.ts`, which `scripts/check.ps1` requires to match the backend OpenAPI.

**Specification:** `docs/roadmap/M3_ARCHITECTURE_AND_PRODUCT_BLUEPRINT.md` §7–§12, and the contract
`docs/roadmap/M3_0_B_API_CONTRACT.md`, which was pushed first in `7c1a47cc`. A refinement in this branch adds
review-state precedence: `rejected`, then `stale`, then `approved`, then `draft`.

**Relation to the earlier slice:** the smaller first slice `feature/m3-0-b-source-admission` (`e14b7ca`: BLOB
storage, its own UI) is **retired**.
* Its remote branch was deleted on 2026-11-22. The commit is preserved by the annotated tag
  `archive/m3-0-b-source-admission`, for reference only.
* It is not to be merged. Its migration `0007` would conflict with this branch's.
* This branch is the M3.0-B backend.

## Implemented

1. **Sources:** manual admission of URL, text or file sources with provenance (`source_category`, `rights_status`,
   `terms_note`, publisher, author, publication date, `origin_policy: manual`). Unknown values stay NULL. Provenance
   is immutable, and archive and unarchive use compare-and-set.
2. **Snapshots:** append-only versions whose bytes are stored as private files under
   `DATA_ROOT/projects/<project public id>/research/sources/<source public id>/snapshots/<snapshot public id><ext>`.
   * The path is generated from public UUIDs, never from user input.
   * Files are written by the new create-only `atomic_create_bytes` (a fsynced stage plus a hard link, which
     refuses to overwrite) and read back to verify.
   * SHA-256 and size are computed by the backend. Every content read re-verifies them, and a mismatch or missing
     file is reported (`integrity`) or refused (`content`, `409`), never repaired.
   * Rows and the file are written in one transaction, and the file is removed if the transaction fails.
3. **Admission policy:**
   * Text types must be UTF-8 with no NUL; `application/json` must parse.
   * PDF, PNG and JPEG must match their magic bytes. Limits are 1 MB for text and 10 MB for files.
   * `original_filename` is display-only and refuses separators, `..` and reserved names.
   * URLs must be absolute lowercase `http`/`https` with no user info.
   * Credential-like values are refused.
   * Nothing is fetched: `FEED_ALLOWLIST` is empty, so there is no SSRF surface.
   * Content is returned only inside JSON, never as HTML or PDF.
4. **Claims and evidence:**
   * A claim has a statement, a criticality and a human-set disposition. `supported` and `contradicted` need
     matching evidence.
   * Evidence cites a same-project snapshot that verifies when cited, with its hash recorded. Locators are checked
     against the stored content: a `text_quote` must occur in it, and a `char_range` must lie within it. `page` is
     PDF-only, and `section` is bounded.
   * `excerpt_sha256` is computed by the backend.
5. **Research packages:** immutable versions (topic, summary, claims) with a canonical `content_sha256` covering
   every cited snapshot's hash.
6. **Content plans:** immutable versions built on one package version, with a canonical hash that includes that
   package version's hash.
7. **Approvals:** append-only records (`approvals`) of `approved` or `rejected` decisions by `local_user`, with an
   optional note and time.
8. **Exact binding:** approve and reject require `expected_sha256` equal to the version's hash, and the record stores
   it.
9. **Stale state, computed on every read:**
   * A newer snapshot of a cited source, or a newer package version, makes the package version stale.
   * A plan version is stale when its package version is no longer effectively approved, or a newer plan version
     exists.
   * A stale version cannot be approved, and plans cannot be created on an unapproved or stale package.
   * Unresolved critical claims block package approval, and an archived project blocks all new work and decisions.
10. **APIs:** 27 project-scoped endpoints, using public UUIDs only, with strict schemas. Validation errors never echo
    input. The existing token and Host/Origin protection applies.

## Migration 0007 (`0007_research_foundation.py`)

* **Tables:** `sources`, `source_snapshots`, `research_packages`, `research_package_versions`, `claims`,
  `claim_evidence`, `content_plans`, `content_plan_versions`, `approvals`.
* **Constraints and indexes:**
  * Every foreign key is `ON DELETE RESTRICT`.
  * CHECK constraints cover enums, lengths, hash formats, a safe `artifact_path` (`projects/…`, no `..`, no
    backslash), the capture method matching type and size, and exactly one approval target.
  * Versions are unique per parent, and indexes follow the access patterns.
* **Triggers:** 18 application-defined triggers make the immutable tables reject UPDATE and DELETE, forbid deleting
  sources, and freeze source provenance.
* **Generation:** created with Alembic autogenerate and then frozen (no application imports, plain indexes). A
  preflight refuses to run if any of the tables already exist.
* **Downgrade:** refuses while any research row exists. It never touches artifact files.
* **Existing data:** no existing table or row changes. Migrations 0005 and 0006 are untouched.

## Endpoints

* **Sources:**
  * `POST|GET /projects/{id}/sources`;
  * `GET /sources/{id}`, `POST /sources/{id}/archive`, `POST /sources/{id}/unarchive`;
  * `POST|GET /sources/{id}/snapshots`;
  * `GET /snapshots/{id}`, `GET /snapshots/{id}/integrity`, `GET /snapshots/{id}/content`.
* **Research packages:**
  * `POST|GET /projects/{id}/research-packages`;
  * `GET /research-packages/{id}`, `POST|GET /research-packages/{id}/versions`;
  * `GET /research-package-versions/{id}`, `POST /research-package-versions/{id}/approve`,
    `POST /research-package-versions/{id}/reject`;
  * `GET /claims/{id}`.
* **Content plans:**
  * `POST|GET /projects/{id}/content-plans`;
  * `GET /content-plans/{id}`, `POST|GET /content-plans/{id}/versions`;
  * `GET /content-plan-versions/{id}`, `POST /content-plan-versions/{id}/approve`,
    `POST /content-plan-versions/{id}/reject`.

## Changed files

* **New:**
  * services: `backend/app/research/{__init__,common,sources,packages,plans}.py`;
  * routes: `backend/app/api/research.py`;
  * migration: `backend/app/db/migrations/versions/0007_research_foundation.py`;
  * tests: `backend/tests/test_research_api.py` (54), `backend/tests/test_research_migration.py` (4).
* **Changed:**
  * `backend/app/db/models.py` (nine models);
  * `backend/app/main.py` (router and validation handler);
  * `backend/app/runtime/atomic.py` (`atomic_create_bytes`);
  * `docs/ARCHITECTURE.md` (§5c, a trigger note, milestones);
  * `docs/roadmap/M3_0_B_API_CONTRACT.md` (review precedence);
  * the generated `frontend/src/api/schema.d.ts`.
* **Updated tests**, for the new head `0007` and the new backup row counts only: `test_db_baseline.py`,
  `test_backup.py`, `test_projects_migration.py`, `test_project_public_ids.py`, `test_migration_index_signatures.py`.

## Tests and results

* **`test_research_api.py` (54):**
  * text and file admission, magic and MIME mismatch, path, filename, size and URL refusals, and credential
    refusal;
  * private-artifact location and create-only writes, including a pre-existing file that is never overwritten;
  * rollback that removes the file when the transaction fails, and tampered or missing file detection;
  * idempotency, the same-URL policy, and the archive lifecycle;
  * claims and evidence with exact hashes and locators, refusal of invalid evidence, same-project and integrity
    checks, and claim rollback;
  * hash-bound, append-only approvals and the critical-claim gate;
  * stale invalidation from a new snapshot through the package to the plan, and newer-version supersession;
  * archived-project gates, immutability triggers, no update or delete routes, public UUIDs only and strict
    schemas, no echo, the token requirement, and no network.
* **`test_research_migration.py` (4):** fresh head with 18 triggers and all-`RESTRICT` foreign keys, upgrade from
  `0006` with existing data unchanged and a verified backup, CHECK guards on snapshot paths and types, and the
  downgrade guard.
* **Migration and baseline suites:** 102 passed.
* **`scripts/check.ps1`, one run: all checks passed.** Backend 975 passed, 21 skipped; API contract current; frontend
  typecheck and lint passed; frontend 58 passed.
* The opt-in Windows tests were not run. M2 G1 remains OPEN / NOT VERIFIED, and credential cleanup stays disabled
  by default. No M1 or M2 code changed.

## Limitations

* **No fetching:** URL and feed retrieval is not implemented (the allowlist is empty), and there is no extraction or
  HTML sanitisation. Content is stored as captured and returned only as JSON data.
* **Page locators:** a `page` locator is checked only for being at least 1; the PDF page count is not parsed.
* **Files inside the transaction:** artifact files (up to 10 MB) are written inside the database write transaction.
  This is bounded but holds the write lock briefly.
* **Request size:** there is no server-wide request-body limit (pre-existing). Limits are applied by schema
  validation after the JSON is parsed.
* **No UI:** the Research Hub UI is Codex's.
