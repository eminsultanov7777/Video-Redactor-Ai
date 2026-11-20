# M2 Batch 3 Implementation Report — SQLite AI Registry and Usage Schema

**Starting SHA:** `73d7ba350e4eb23e0fb801826b3682d14343a2b1`
**Starting `origin/main`:** `48d503a0c1c63ccdcc40ad2eb3ecdba047e32ec9`
**Final implementation commit SHA:** reported in the delivery response (a commit cannot contain its own object ID)
**Branch:** `feature/m2-ai-provider-gateway`

## Schema delivered

Added exactly four tables in Alembic revision `0003`, parent `0002`:

- `ai_providers`: non-secret configuration, opaque SecretStore reference, key timestamp and bounded last-test state.
- `ai_models`: curated provider model metadata and optional fixed-point prices.
- `ai_defaults`: optional singleton default model; no default row is seeded.
- `ai_usage`: durable, idempotent per-outbound-attempt ledger with job/project attribution and dispatch-time pricing snapshot.

All price and cost values use SQLite `INTEGER`: configured rates are nano-currency-units per 1,000,000 tokens; ledger costs are integer nano-currency-units (10^-9 of the currency unit). Currency columns are `CHAR(3)` with uppercase three-letter checks. Price metadata requires currency, non-empty source and effective timestamp whenever any rate is present; explicit zero remains distinct from NULL. Unavailable usage/cost remains NULL. No price calculation or provider price data was added.

`secret_ref` stores only the 32-character lowercase UUID hex component from Batch 2's `SecretReference.opaque_id`; the Credential Manager target, credential, key hint and serialized reference are not stored. No prompt, completion, raw provider payload or project table was added.

Checks bound provider test status, model availability and metadata source, attempt outcome, usage source and cost source. Token/rate/cost values are non-negative; JSON, singleton, currency, cost/snapshot consistency and usage state/timestamp constraints are enforced. Uniqueness covers secret references, provider/model IDs and usage idempotency keys. Required indexes are present. Provider, model, default, usage and job references use restrictive foreign-key behavior to preserve registry and audit history; `project_id` intentionally has no FK. Downgrade drops usage, defaults, models, then providers; M1 tables are unchanged.

## Backup and migration verification

Fresh initialization reaches `0003`, with no automatic provider/model/default/usage rows. An existing `0002` database upgraded through the existing `db upgrade` path is backed up and verified first; the backup remains at `0002`, and settings, jobs, steps and logs survive the upgrade. The migration can downgrade to `0002` and re-upgrade to `0003`. Fresh and upgraded schemas match SQLAlchemy metadata, including named CHECK constraints.

## Files changed

- `backend/app/db/models.py`
- `backend/app/db/migrations/versions/0003_ai_gateway.py`
- `backend/tests/test_db_baseline.py`
- `backend/tests/test_ai_schema.py`
- `backend/tests/test_backup.py` (expected row counts include the four new tables)
- `docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md` (records the bounded schema values and consistency rules confirmed by implementation)
- `docs/roadmap/M2_BATCH_3_IMPLEMENTATION_REPORT.md`

## Tests executed

- `uv run --frozen --extra dev pytest tests/test_ai_schema.py tests/test_db_baseline.py -q -p no:cacheprovider` — **22 passed**.
- `uv run --frozen --extra dev pytest tests/test_db_baseline.py tests/test_backup.py tests/test_job_handlers.py tests/test_jobs_api.py tests/test_job_runtime.py tests/test_storage_security.py -q -p no:cacheprovider` — **107 passed, 1 skipped, 1 upstream Starlette/AnyIO deprecation warning**. The skip is the Windows symlink-privilege case (`WinError 1314`).
- `uv run --frozen --extra dev pytest -q -p no:cacheprovider` — **293 passed, 7 skipped, 1 warning in 75.48s**. Skips include the opt-in Credential Manager integration, symlink privilege test, and opt-in Windows Job Object smoke tests.
- `git diff --check` — **passed**.

No paid provider calls were made. No deviations from the requested four-table scope were introduced. Batch 4 has not started.

## Remaining risks

Schema constraints protect persisted shape and accounting provenance, but do not implement provider/model service validation, API write policy, ledger append/update transactions, price arithmetic, or automated orphan credential reconciliation; those remain later-batch behavior. The restrictive foreign keys intentionally require a future retention/administrative deletion policy rather than cascading away audit rows.
