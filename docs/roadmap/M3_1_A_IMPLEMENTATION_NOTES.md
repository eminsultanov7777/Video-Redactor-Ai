# M3.1-A implementation notes

Branch `feature/m3-1-a-foundation`, based on `feature/m3-1-b-core` at `3b7ee9b`. Specification:
`docs/roadmap/M3_1_IMPLEMENTATION_SPEC.md` at `a227596`, §§12.1–12.3 and §13 (batch M3.1-A).

`STUDIO_ENABLE_AI_WORKFLOWS` defaults to `false`. No stage handler and no workflow job type exists, so no stage can
start even with the flag on (`409 stage handler not available`). No provider is called anywhere.

## What is implemented

* **Migration 0008:**
  * the ten new tables;
  * `projects` cloud opt-in columns, added with `ADD COLUMN`; every existing project becomes confidential;
  * rebuilds of `claim_evidence`, `approvals`, `research_package_versions` and `content_plan_versions`. Each rebuild
    has a read-only preflight, drops and recreates the 0007 triggers, compares rows with `EXCEPT` both ways, and
    verifies the index signatures and the full trigger set;
  * the workflow triggers;
  * a guarded downgrade.
* **Services** (`backend/app/workflows/`):
  * `state.py`: `derive_run_state`, stage-run status derived from the job, and stale propagation;
  * `runs.py`: runs, stage runs, the ledger summary and the transactional stage start;
  * `cloud.py`: enable and disable, `provider_contact`;
  * `authorizations.py`: fail-closed creation, plus the `consume` and `dispatch` compare-and-set transitions for the
    M3.1-C worker;
  * `extractions.py`: extraction derivation, persistence and verification;
  * `scripts.py`: script versions and fact-check reports, persisted in the caller's transaction and idempotent.
* **`JobQueue.enqueue_in(session, …)`** and `HandlerRegistry.enqueue_in`: the same validation as `enqueue`, run
  inside the caller's transaction.
* **API** (`backend/app/api/workflows.py`):
  * the acknowledgement and cloud enable/disable routes;
  * create, list and detail for runs, plus abandon;
  * authorizations and the four stage-start routes;
  * stage-run detail;
  * extraction, script, script-version and report reads.
* **M3.0-B audit conditions:**
  * `BodySizeLimitMiddleware` counts the bytes actually received (chunked bodies included) before any parsing;
  * `locator_verified` on evidence (see the next section);
  * raw evidence and extracted evidence stay separate;
  * the 0007 triggers are recreated after every rebuild.

## PDF page locators

`page` and `section` locators are **not verified** against content. There is no PDF parser, so no page count is
read, and a section name has no checkable anchor. Evidence responses carry `locator_verified: false` for them and
`true` for `text_quote`, `char_range` and `extract_quote`. The stored data and the M3.0-B canonical hash are unchanged.

## Deviations from the specification

1. **Version tables are rebuilt rather than altered with `ADD COLUMN`.** A column added with `ADD COLUMN` can carry
   only a column-level `REFERENCES`. SQLite reflection reports that foreign key unnamed and without
   `ON DELETE RESTRICT`, so the next batch rebuild would silently weaken it. The two version tables are therefore
   rebuilt under the same discipline.
2. **`created_by_stage_run_id` uniqueness uses a plain UNIQUE index, not a partial index.** SQLite already allows
   any number of NULLs in a UNIQUE index, so the meaning is the same. Rebuild preflights refuse partial indexes.
3. **The stage job payload names the authorization `paid_use_grant_id`.** The M1 payload filter refuses every key
   containing "authorization", and it is not weakened.
4. **Fact-check findings use `code` (deterministic) or `assessment` (agent).** The finding table separates the two
   kinds with a CHECK constraint.

## Extraction and evidence integration (`feature/m3-1-extraction-evidence`)

* `ExtractionService.extract` runs `html-text/1` on the verified raw bytes and records the exact output, create-only.
  Callers no longer supply extraction bytes. An existing record is reused only after full verification and is never
  replaced.
* `verify_extraction` reports four facts:
  * the artifact against its record;
  * the record's binding to the snapshot hash;
  * the raw snapshot's integrity;
  * the derivation: the recorded extractor, re-run on the verified raw bytes, reproduces the recorded SHA-256, size
    and truncation flag.

  `GET /snapshot-extractions/{id}` serves the text only when all four verify.
* The human version route accepts `extract_quote` with `extraction_id`, checked by `_check_extract_locator` (which uses
  `verify_extract_quote`); `_check_locator` is unchanged. For `extract_quote` only, the canonical evidence object adds
  `extractor` and `extraction_sha256`.
* Package review re-verifies every cited extraction. A failure reports `extraction <id> failed integrity` and blocks
  approval. Every review path (plans, scripts, run state, authorizations, stage start) now requires the data layout,
  so none can skip the check.
* No public route creates an extraction; the Research stage (next batch) will create them.

## Still deferred (Research stage batch)

* The AgentSpec registry check at stage start, `GET /agent-specs`, and the stage-start dry render.

## Later batches (not part of M3.1-A)

* Stage handlers, catalog registration under the flag, and the dispatch boundary in the worker (M3.1-C).
* Script-version approve/reject (G-S, M3.1-D).
