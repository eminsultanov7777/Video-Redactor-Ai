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
  * `extractions.py`: persistence only;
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

## Deferred integration points (waiting for the M3.1-B audit fixes)

* **Extractor and re-derivation:**
  * `ExtractionService.record` stores bytes handed to it, and nothing calls `extract_html`;
  * `ExtractionIntegrity.derivation` is always `not_checked`.
* **`extract_quote` evidence:**
  * the human version route refuses it with `422 extract_quote evidence is not available yet`;
  * `_check_extract_locator` (which uses `evidence.verify_extract_quote`), the canonical-hash keys `extractor` and
    `extraction_sha256`, and the `extraction <id> failed integrity` stale reason are still to come.
* **AgentSpec registry:**
  * stage start validates only the format of `agent_spec`;
  * the current-version and hash check (409) is still to come;
  * `GET /agent-specs` is not exposed.
* **Stage-start dry render** (`422 input_too_large` / `too_many_messages`). It has to run before the job is
  inserted, inside `WorkflowService.start_stage`.

## Later batches (not part of M3.1-A)

* Stage handlers, catalog registration under the flag, and the dispatch boundary in the worker (M3.1-C).
* Script-version approve/reject (G-S, M3.1-D).
