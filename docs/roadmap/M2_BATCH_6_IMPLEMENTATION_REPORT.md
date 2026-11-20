# M2 Batch 6 — AI Management API and Connectivity Jobs

**Branch:** `feature/m2-ai-provider-gateway` · **Starting commit:** `09d6b73c6021a256f1dc53347e0bcbe8c66ebeca`
· **Final commit:** the commit that adds this report (its SHA is given in the delivery message; a
report cannot contain its own commit hash). `main` is untouched. No frontend UI work.

## Scope delivered

* Local management API under `/api/v1/ai` (`backend/app/api/ai.py`) over a configuration service
  (`backend/app/ai/admin.py`).
* Typed job `ai.provider_test` (`backend/app/jobs/ai_jobs.py`, registered in
  `backend/app/jobs/catalog.py`) on the existing M1 `JobRunner`; no second queue or worker.
* Gateway probe `SQLAlchemyModelGateway.test_provider` (`backend/app/ai/gateway.py`), ledger
  `UsageLedger.begin_provider_test` (`backend/app/ai/ledger.py`), manager
  `ProviderManager.resolve_provider_for_test` (`backend/app/ai/manager.py`), `ModelGateway.test_provider`
  protocol method (`backend/app/ai/adapters/base.py`), `AIRuntime.admin` (`backend/app/ai/service.py`).
* Migration `0004` and the matching model change (`backend/app/db/models.py`).
* OpenAPI regenerated; `frontend/src/api/schema.d.ts` regenerated (types only, no UI code).

## Migration 0004 (`0004_model_less_provider_tests.py`)

* `ai_usage.model_id` becomes nullable; new CHECK `ck_ai_usage_model_required_except_provider_test`:
  `model_id IS NOT NULL OR purpose = 'provider_test'`. `provider_id` stays `NOT NULL` with its foreign key;
  `model_id` keeps its foreign key to `ai_models.id`.
* Alembic batch mode (SQLite table rebuild); rows, foreign keys, the unique idempotency key and all
  indexes are preserved (tested by comparing every row and the index list before and after).
  `python -m app db upgrade` writes and verifies a backup first (tested: backup revision `0003`).
* Downgrade refuses while model-less rows exist (no deletion of audit rows, no invented model IDs);
  without such rows it restores `NOT NULL` and drops the CHECK. Earlier migrations were not edited.
* Fresh-vs-upgraded schema parity (existing `test_db_baseline`/`test_ai_schema` checks) passes at head
  `0004`; two tests that hard-coded head `0003` now compare with `head_revision()`.

## API endpoints (all require the studio token; Host/Origin rules and JSON-only writes unchanged)

| Method & path | Behaviour |
| --- | --- |
| `GET /api/v1/ai/providers` | Registered providers (Gemini, OpenRouter): enabled, `key_configured`, `key_updated_at`, last test status/time/error category. `no-store`. |
| `GET /api/v1/ai/providers/{id}` | One provider; `404` unknown, `422` malformed ID. |
| `PUT /api/v1/ai/providers/{id}` `{enabled}` | Enable/disable. Enabling inserts missing curated models (`availability="unknown"`, no prices); never modifies/deletes model rows or changes the default. |
| `PUT /api/v1/ai/providers/{id}/key` `{api_key}` | Add or replace; response `{provider_id, key_configured, key_updated_at}` only. Printable ASCII, 1–512 chars. A key change clears the last test result. |
| `DELETE /api/v1/ai/providers/{id}/key` | Deletes the credential, then clears the reference. Idempotent. |
| `POST /api/v1/ai/providers/{id}/test` `{}` | `202 {job_id, status, status_url}`; `404` unknown, `409` disabled or no key. |
| `GET /api/v1/ai/models[?provider=]` | Curated catalog merged with registry rows: registered, enabled, availability, limits, `pricing_tier` (informational), `price_configured`, `is_default`. |
| `GET/PUT /api/v1/ai/default-model` `{model_id}` | Select an existing, enabled, text-capable model of an enabled provider (`404`/`409` otherwise). `usable` is true only when the model is `available`. |
| `GET /api/v1/ai/usage` | Ledger rows, newest first, filters provider/model/purpose/outcome, `limit ≤ 200`, keyset cursor. No prompt or provider content exists to return. |
| `GET /api/v1/ai/usage/summary[?since=&until=]` | Per provider/model: attempts, succeeded, known token sums (`null` when none known), unknown-usage count, one cost total per currency (never summed across currencies), unknown-cost count. |

Errors: `404`/`409`/`422`/`503` (credential store unavailable)/`500` (credential store failure), each with
a fixed message. There is no prompt/generation endpoint.

## `ai.provider_test` job lifecycle

1. The API checks the provider (registered, enabled, key configured) and enqueues the job with payload
   `{"provider_id": ..., "timeout_seconds": 30.0}` (strict model; `0 < timeout ≤ 120`; extra fields such
   as `api_key` are rejected). Light job, `RetryPolicy.FAIL`, `max_attempts=1`, not startable through
   `POST /api/v1/jobs`. Visible and pollable through the normal Jobs endpoints.
2. The worker handler records the provider's current secret reference, then calls
   `gateway.test_provider` with attribution purpose `provider_test`, `job_id`, and idempotency key
   `provider_test:{job_id}:{attempt}`.
3. The gateway re-resolves the provider (still enabled, key configured, adapter registered — otherwise a
   `configuration` failure with **no** outbound request and no ledger row), reads the key from the
   SecretStore, inserts the `started` ledger row (`model_id NULL`, usage/cost `unavailable`, tokens/cost/
   currency `NULL`), calls `adapter.test_connection()` exactly once (Gemini `GET /v1beta/models?pageSize=1`,
   OpenRouter `GET /api/v1/key`; empty request body, no generation), and finalizes the row
   (`succeeded`, `failed`, `timeout`, `cancelled` or `unknown`).
4. The handler stores `last_test_status`/`last_tested_at`/`last_test_error_code` (category only) — but
   only if the tested key is still the configured key. On failure the job fails with
   `provider test failed (<category>): <fixed public message>`.
5. Cancellation: the M1 runner cancels the handler; the in-flight request is cancelled, the ledger row
   becomes `cancelled`, and the provider status is left unchanged. Timeouts are enforced by the adapter's
   bounded HTTP timeout and recorded as `timeout`.

## Security decisions

* Keys are write-only: accepted as `SecretStr`, stored only through `SecretLifecycle` in the OS
  credential store; SQLite holds only the 32-hex opaque reference. Replacement uses a compare-and-set
  activation; an uncertain activation keeps both credentials and returns a generic `500`.
* Validation errors on `/api/v1/ai/*` return only `type`, `loc`, `msg` (no `input`/`ctx`), so a rejected
  key is never echoed (tested with seven malformed bodies).
* Key and job payload/result/log/error, and every text value in every SQLite table, are asserted free of
  the canary keys and of a canary placed in a provider error body.
* No CORS middleware added; Host/Origin/token checks covered per route.
* OpenRouter privacy preferences (`data_collection: deny`, `zdr: true`) and Gemini settings unchanged;
  the probes do not send them because they are metadata requests, not completions.
* No automatic failover, no retries beyond the single M1 attempt, no background probing.

## Tests

New: `backend/tests/ai/test_ai_management.py` (43 tests: authentication per route, CORS absence, no
generation endpoint, providers, re-enable preserves rows, strict payloads, key create/replace/delete,
key-change resets status, no echo in validation errors, store unavailable/failing, models, default
selection, test-job preconditions, Gemini and OpenRouter success jobs, auth failure, timeout,
cancellation, outage isolation, provider disabled after queueing, key replaced during probe, ledger
purpose guard, usage summary currencies/unknowns, usage paging/filters, job payload bounds) and
`backend/tests/test_ai_migration_0004.py` (3 tests: 0003→0004 row/index preservation with backup,
CHECK/FK behaviour, guarded downgrade and re-upgrade).

Run: `uv run --frozen pytest -q tests/ai tests/test_jobs_api.py tests/test_api_security.py
tests/test_job_runtime.py tests/test_job_cancellation.py tests/test_db_baseline.py tests/test_ai_schema.py
tests/test_ai_migration_0004.py tests/test_source_safety.py tests/test_worker_restart.py` →
**396 passed, 1 skipped** (the skip is the pre-existing opt-in Windows Credential Manager integration
test). Frontend `npx tsc -b --noEmit` passes with the regenerated types. The full `scripts/check.ps1`
suite was not re-run in this batch.

**No real API calls:** every provider request used `httpx.MockTransport`; the autouse
`no_real_network` fixture fails any real HTTP request. Only fake canary keys were used.

## Remaining issues

* Curated models are registered with `availability = "unknown"`, and the gateway generates only with
  `available` models, so no generation can run until a model-availability check exists (deliberately
  not claimed by a key probe). This needs a decision in a later batch.
* A credential left behind by an uncertain replacement or a failed old-key deletion is logged but has
  no cleanup tool yet.
* `ai.provider_test` jobs cannot be retried through `/api/v1/jobs/{id}/retry` (not user-startable); start
  a new test instead.
* `python -m app openapi` output (`backend/openapi.json`) is untracked by convention; only
  `schema.d.ts` is committed.
