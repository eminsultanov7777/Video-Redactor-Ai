# M2 Batch 8 — Hardening and Release Gate: Implementation Plan

**Status:** Implemented except 8.3 (evidence-gated) and the optional 8.7–8.9; see `M2_BATCH_8_IMPLEMENTATION_REPORT.md` and `M2_RELEASE_CHECKLIST.md`. The text below is the original plan.
**Branch inspected:** `feature/m2-ai-provider-gateway` at `6ae8fb5f589f7dfa5091e446fff0ffa012b47580`
(Batch 7 `b543e5e` plus the M3 blueprint docs commit). `origin/main` is `48d503a`.
**Inputs read:** M2 specification; Batch 4, 5 (Gemini, OpenRouter), 6 and 7 reports; the M3 Architecture and
Product Blueprint; the current code in `backend/app/ai/`, `backend/app/jobs/ai_jobs.py`, `backend/app/api/ai.py`
and `frontend/src/pages/ai/`. The independent Batch 6 audit is not checked into the repository; its one
finding used here (the cancellation race) is taken from the user's message of the Batch 7 session.

## 1. Executive summary

M2 is functionally complete through Batch 7, but three things stand between it and a usable, releasable
gateway:

1. **A correctness bug (blocker):** `ai.provider_test` can record a provider test result for a job that
   ends `cancelled`.
2. **A capability gap (blocker for a usable M2, hard prerequisite for M3.1):** no model can ever become
   `available`, so the gateway cannot run any generation. The fix is a separate, explicit, ledgered
   *model check* job that uses non-billable model metadata where the provider offers it. A key test
   never marks models available.
3. **An operational gap (blocker):** credentials orphaned by an uncertain replacement or a failed old-key
   deletion are only logged. They need an explicit, auditable administrative cleanup that can never
   delete the active credential.

Everything else is release verification: one full `scripts/check.ps1`, migration up/down checks,
secret-leak scans, the opt-in Windows Credential Manager integration test, an end-to-end mocked
workflow, and M2 operational documentation.

**No new migration is required.** The recommended design reuses `ai_models.availability` and
`ai_models.last_validated_at`, the existing ledger (a model check has a real `model_id`, which the 0004
CHECK already allows), and enumerates Credential Manager targets instead of adding a cleanup table.

**Recommended start:** sub-batch **8.1** (cancellation race). It is small, isolated and independent of
every other sub-batch.

## 2. Current architecture assumptions (verified at `6ae8fb5`)

* One FastAPI process and one worker process share one SQLite database (WAL, `BEGIN IMMEDIATE` writes).
  The worker runs M1 `JobRunner`; `JobContext.ai_gateway` is `SQLAlchemyModelGateway`.
* Key writes (`AIAdmin.set_key`/`delete_key`) run **only in the API process**. The worker only reads
  credentials (`SecretStore.get`).
* `ai.provider_test` (`backend/app/jobs/ai_jobs.py`): light, `RetryPolicy.FAIL`, `max_attempts=1`, not
  user-startable via `/api/v1/jobs`. Sequence today: snapshot `secret_ref` → `gateway.test_provider` →
  `_record_status(...)` (success or failure) → `ctx.check_cancelled()` → return.
* The runner marks a job `cancelled` whenever `state.stop_reason == "cancelled"` at the end, even if the
  handler returned a result. Cancellation reaches the handler through the lease keeper
  (`handler.cancel()`), at most every `heartbeat_seconds`.
* Models: enabling a provider inserts curated rows with `availability="unknown"`,
  `metadata_source="curated"`, `last_validated_at=NULL`. `ProviderManager._load` refuses generation
  unless `availability == "available"`. Nothing sets `available` today.
* Ledger: one row per outbound attempt; `model_id` may be NULL only for `purpose='provider_test'`.
* SecretStore protocol: `put/get/delete/contains`. Windows targets are
  `GTA6MediaStudio:ai:v1:{provider_id}:{opaque_uuid_hex}`; SQLite stores only the hex. Cleanup failures in
  `AIAdmin.set_key` are logged without identifiers and otherwise forgotten.
* Adapters: Gemini probe `GET /v1beta/models?pageSize=1` (`x-goog-api-key`); OpenRouter probe
  `GET /api/v1/key` (Bearer). OpenRouter generation always sends
  `{"allow_fallbacks": false, "require_parameters": true, "data_collection": "deny", "zdr": true}`.
* Frontend: AI Provider Manager (`/providers`, `/providers/models`, `/providers/usage`) uses generated
  types; test jobs are polled with `useJob`; "Run a new test" creates a new job; the job page hides retry
  for `ai.provider_test`.

## 3. Mandatory release blockers vs optional improvements

| ID | Item | Class |
|---|---|---|
| 8.1 | Provider-test cancellation race fix + deterministic regression tests | **Blocker** |
| 8.2 | Model availability check (`ai.model_check`), Gemini metadata path | **Blocker** (without it M2 cannot generate; M3.1 depends on it) |
| 8.3 | OpenRouter model availability (metadata only, if docs prove privacy eligibility) | **Blocker if verifiable; otherwise documented limitation** |
| 8.4 | Credential reconciliation and explicit cleanup | **Blocker** |
| 8.5 | Frontend: model check action, cleanup state, clearer test outcomes | **Blocker** for 8.2/8.4 UI; copy polish optional |
| 8.6 | Release verification, leak scans, Windows integration, docs | **Blocker** |
| 8.7 | Stale `started` ledger rows: explicit reconciliation to `unknown` | Optional |
| 8.8 | Generation-backed model check with charge confirmation | Optional; recommend deferring |
| 8.9 | Opt-in, explicitly named live smoke test (never in CI) | Optional; recommend deferring |

Order: 8.1 → 8.2 → 8.3 → 8.4 → 8.5 → 8.6. 8.1 and 8.4 are independent and may be done in either order;
8.5 depends on the API contracts of 8.2–8.4; 8.6 runs last.

## 4. Detailed implementation sequence

### 8.1 Provider-test cancellation race (blocker)

**Problem.** After `gateway.test_provider` returns or raises, `_record_status` writes
`last_test_status` before anything checks for cancellation. If the user cancels in that window (or the
lease keeper has already seen `cancel_requested=1` but the handler has not reached a check point), the
job ends `cancelled` while the provider shows a new success/failure.

**Fix (minimal, two layers):**

1. In `provider_test`, call `ctx.check_cancelled()` immediately after the gateway call returns and
   immediately before each `_record_status` (success and failure paths). This covers the common case and
   keeps M1 semantics (`JobCancelled` → `cancelled`).
2. Make the write itself refuse a cancelled job, so the check-then-write gap cannot leak:
   `_record_status(database, provider_id, secret_ref, error_code, job_id)` adds
   `AND NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.id = :job_id AND jobs.cancel_requested = 1)` to the
   existing compare-and-set `UPDATE` (same `BEGIN IMMEDIATE` transaction, so it serializes with
   `JobQueue.request_cancel`). If the update is refused because of cancellation, call
   `ctx.check_cancelled()` / raise `JobCancelled` so the job ends `cancelled`.

**Residual case (documented, not a bug):** a cancel requested *after* the status commit can still end the
job `cancelled` (the runner honours `stop_reason`). The probe had genuinely completed and its result was
recorded before the request, so the status is truthful. The handler logs "result recorded before the
cancellation request". The ledger row stays `succeeded`/`failed` (the outbound attempt really completed);
this is unchanged ledger semantics.

**Files:** `backend/app/jobs/ai_jobs.py`; new `backend/tests/ai/test_provider_test_cancellation.py`
(or an addition to `test_ai_management.py`).

**Tests (deterministic, no sleeps/timing):**
* A fake `ModelGateway` whose `test_provider` calls `queue.request_cancel(job_id)` synchronously and then
  returns success → run `JobRunner` until terminal → job `cancelled`, provider `last_test_status IS NULL`.
* Same with the fake raising `ProviderError(AUTHENTICATION)` after requesting cancellation → job
  `cancelled`, status NULL, error code NULL.
* Direct unit test of `_record_status` with `jobs.cancel_requested = 1` → returns `False`, row unchanged
  (proves the SQL guard without relying on scheduling).
* Regression: existing success/failure/timeout/cancel-during-request/key-replaced tests still pass.

**Acceptance:** no code path writes provider test status for a job whose `cancel_requested` was set
before the write; M1 lifecycle unchanged; no new job type, column or API.
**Risks:** low. Watch that the guard never blocks the non-cancelled path (covered by existing tests).
**Complexity:** S (≈ half a day).

**Status (implemented):** `_record_status` now takes the job ID and, inside its write transaction,
returns `cancelled` without writing when `jobs.cancel_requested = 1`; `_store_outcome` calls
`ctx.check_cancelled()` first and raises `JobCancelled` on a refused write, on both the success and failure
paths. The residual case logs "the test result was recorded before the cancellation request". Tests:
`backend/tests/ai/test_provider_test_cancellation.py` (4 tests; the two runner tests fail on the pre-fix
handler, verified). Full `scripts/check.ps1`: all checks passed (backend 557 passed, 7 skipped; frontend 34).

### 8.2 Model availability — mechanism and Gemini (blocker)

**Principles.**
* Availability is per model, set only by a model-specific check. A provider key test never changes it.
* Three states keep their meaning: `available` = the provider's metadata, fetched with this key at
  `last_validated_at`, lists the model as servable for text generation; `unavailable` = the provider
  explicitly says the model does not exist / is not accessible (404/403 for that model, or listed without
  text generation); `unknown` = not checked, or the check was inconclusive (timeout, connection, 5xx,
  rate limit, auth failure, invalid response). Rule for an inconclusive check: leave `availability` and
  `last_validated_at` unchanged and report the failure in the job. Stale evidence is handled by
  invalidation on key change (below), not by inconclusive checks.
* Evidence is invalidated (reset to `unknown`, `last_validated_at = NULL`) whenever it may no longer
  apply: key replaced or removed (`AIAdmin._activate`, `delete_key`). Disabling a provider does not
  change availability (it is already blocked by `enabled`).
* "Available" does not mean free, within quota or privacy-eligible on the account's tier; the UI says so.
* No automatic or background checks; no checks triggered by enabling a provider or saving a key.

**New job `ai.model_check`** (same pattern as `ai.provider_test`): light, `RetryPolicy.FAIL`,
`max_attempts=1`, not user-startable via `/api/v1/jobs`. Payload `{model_id, timeout_seconds}` only.
Handler: resolve model (registered, provider enabled, key configured) → `gateway.check_model(...)` →
cancellation check → guarded write of `availability`/`last_validated_at` (same `cancel_requested` guard
and same `secret_ref` CAS as 8.1, so a key change during the check discards the result).

**Gateway/adapter contract (additive):**
* `ProviderAdapter.check_model(model: ModelInfo, *, credential, timeout_seconds) -> ModelAvailability`
  where `ModelAvailability(model_id, status: available|unavailable, provider_request_id?)`; inconclusive
  outcomes raise `ProviderError` with the existing categories.
* `SQLAlchemyModelGateway.check_model(reference, *, attribution, timeout_seconds)` mirrors
  `test_provider`: resolve (without requiring `available`), credential via SecretStore, ledger
  `begin_attempt` with purpose `model_check` and the real `model_id` (allowed by the 0004 CHECK; no price
  snapshot needed — usage/cost `unavailable`, tokens/cost/currency NULL), one adapter call, terminal
  outcome. `ProviderManager` gets a `resolve_for_model_check` that requires provider enabled + key + model
  registered and enabled, but not availability.

**Gemini (direct API):** `GET https://generativelanguage.googleapis.com/v1beta/models/{provider_model_id}`
(`models.get`) with `x-goog-api-key`; non-billable metadata; no prompt is sent, so free-tier data-use
terms are not engaged. `available` iff 200, `name == "models/{code}"`, and `supportedGenerationMethods`
contains `generateContent`. 404 → `unavailable`; 403 → `unavailable` with `permission`; others →
inconclusive. Optionally compare `inputTokenLimit`/`outputTokenLimit` with the curated values and log a
mismatch (do **not** rewrite curated limits or the default). Re-verify the endpoint and fields against
Google's documentation at implementation time.

**API (additive):**
* `POST /api/v1/ai/models/check` with body `{"model_id": "..."}` (body, not path: OpenRouter IDs contain
  `/` and `:`) → `202 {job_id, status, status_url}`; `404` unknown model, `409` provider disabled / no key /
  model not registered or disabled.
* `ModelOut` gains `last_validated_at: datetime | null` (read-only, additive).
* Regenerate `openapi.json` → `schema.d.ts`.

**Files:** `backend/app/ai/contracts.py` (`ModelAvailability`), `adapters/base.py` (protocol method),
`adapters/gemini.py` (`check_model`), `gateway.py`, `manager.py`, `admin.py` (invalidation on key change,
`ensure_model_checkable`, `last_validated_at` in `ModelStatus`), `jobs/ai_jobs.py`, `jobs/catalog.py`,
`api/ai.py`, `frontend/src/api/schema.d.ts`; tests in `tests/ai/test_gemini_adapter.py`,
`tests/ai/test_gateway.py`, `tests/ai/test_ai_management.py` (or a new `test_model_check.py`).

**Tests:** Gemini mocked transport: 200 with/without `generateContent`, 404, 403, 401, 429, 5xx, timeout,
redirect, wrong `name`, oversized body, key never in URL/logs; gateway: one ledger row with
`purpose='model_check'`, real `model_id`, usage/cost unavailable; job: success → `available` +
timestamp; 404 → `unavailable`; timeout → unchanged; cancellation (8.1 pattern) → unchanged; key
replaced mid-check → unchanged; provider key test never changes any model row; key replace/remove resets
availability to `unknown`; `ProviderManager` then permits generation only for `available` models; no
automatic check on enable/key save; API 202/404/409/422 and no key in any response.

**Acceptance:** a Gemini curated model can become `available` only through an explicit, ledgered,
non-billable check; generation then works end-to-end through mocked transports.
**Risks:** Google may list a model that the key's tier/quota cannot actually serve (documented: available
≠ quota); endpoint/field drift (re-verify docs).
**Complexity:** M (≈ 2 days).

**Status (implemented, see `M2_BATCH_8_IMPLEMENTATION_REPORT.md`):** as planned, with two deliberate
differences. (1) Only HTTP 404 from `models.get` is a definite `unavailable`; 403 is treated as an
inconclusive `permission` error, because Google uses it for key/project problems that say nothing about the
model. (2) The adapter capability is an optional `ModelAvailabilityChecker` protocol rather than a required
`ProviderAdapter` method, so OpenRouter (8.3) is refused with `409` before any request instead of needing a stub.
Verified against Google's API reference (`GET /v1beta/models/{model}`, `name` = `models/{model}`,
`supportedGenerationMethods` such as `generateContent`); the reference states nothing about billing or 404s.

**Audit remediation (Codex 8.2 audit, findings M1 and M2):** `available` is now described everywhere
(API field descriptions, contract docstring, UI labels "Listed by provider metadata" / "Metadata confirmed")
as metadata-confirmed, not generation access. A 404 is `unavailable` only with an explicit model-not-found
code; a generic, ambiguous or malformed 404 is inconclusive and leaves the stored state unchanged. Low
findings L1 (loose version-suffix name match) and L2 (succeeded ledger row on a cancelled job) remain open.
Terminology correction: `unavailable` is labelled "Not available for text generation" (not "not found"),
and the check result carries `reason` = `not_found` | `no_text_generation`; no new stored state.

### 8.3 OpenRouter model availability (blocker if verifiable)

**Difference from Gemini:** OpenRouter's model list is a public catalog; listing a model does not prove that
an upstream endpoint satisfying our mandatory `data_collection: deny` + `zdr: true` +
`require_parameters: true` exists, or that the account's plan allows data-policy routing (the M3 blueprint
notes it may be unavailable on the free plan). Marking a model `available` from the catalog alone would
be false for exactly the requests the adapter sends.

**Plan:** at implementation time, verify in OpenRouter's official docs whether a metadata endpoint (for
example the per-model endpoints listing `GET /api/v1/models/{author}/{slug}/endpoints`) exposes, per
endpoint, data-retention / training policy fields sufficient to decide ZDR + no-collection eligibility.
* **If yes:** `check_model` → `available` iff at least one endpoint is listed as ZDR-eligible and
  non-collecting and the model supports the parameters we send; `unavailable` if the model is absent or no
  endpoint qualifies; otherwise inconclusive. Treat `:free` variants the same; do not consume free quota.
* **If no:** OpenRouter `check_model` raises a fixed `configuration`-category result meaning "not
  verifiable without generation"; OpenRouter models stay `unknown`; the UI explains why; generation via
  OpenRouter stays blocked. Record this as a known limitation (and as input to the optional 8.8).

**Files:** `adapters/openrouter.py`, `tests/ai/test_openrouter_adapter.py`, docs. **Tests:** mocked
catalog/endpoints responses for eligible, ineligible, missing, malformed; privacy-preference constant
test unchanged. **Complexity:** S–M. **Risk:** documentation does not settle eligibility → OpenRouter
remains unusable for generation in M2 (acceptable, honest).

**Status (resolved as a documented limitation):** the "if no" branch applies. Official OpenRouter
documentation does not establish that a model can be served under `zdr: true` + `data_collection: deny`,
so no OpenRouter check was implemented, OpenRouter models stay `unknown`, and `POST /api/v1/ai/models/check`
keeps refusing them with `409` before any request. Evidence and the exact missing information are in
`M2_BATCH_8_IMPLEMENTATION_REPORT.md` section 8.3. Guard tests were added to `backend/tests/ai/test_model_check.py`.

### 8.4 Credential reconciliation and explicit cleanup (blocker)

**States to handle** (from `SecretCleanupPendingError` and admin paths):
* `ACTIVATION_UNCERTAIN` — new credential written, DB switch outcome unknown: both kept.
* `DECLINED_REPLACEMENT` cleanup failed — new credential orphaned, old still active.
* `OLD_CREDENTIAL` — new active, old (stale) left behind.
* Failed `delete_key` before the DB reference was cleared — active reference points to a missing
  credential (`key missing`), or a credential deletion failed and the reference still points to it
  (retrying `DELETE` resolves it).
* Activation exception after `create` in the no-previous-key path — possible orphan.

**Design (no migration):** derive state from the two sources of truth instead of persisting a list.
* Extend the `SecretStore` protocol with `list_references() -> list[SecretReferenceInfo]` returning
  `(provider_id, opaque_id, last_written_at)` for targets matching `GTA6MediaStudio:ai:v1:*`, implemented
  with `win32cred.CredEnumerate(Filter=...)`; parse targets strictly (unparseable targets are ignored and
  counted, never deleted). Update `InMemorySecretStore` accordingly.
* `AIAdmin.credential_report()` → per provider: `active` (DB ref present in the store), `active_missing`
  (DB ref absent from the store), `orphaned` (store refs not referenced by the DB). Counts and timestamps
  only — never targets or opaque IDs in responses or logs.
* Explicit cleanup action, run as an M1 job `ai.credential_cleanup` (durable audit through job logs and
  result counts): payload `{provider_id}`; for each orphan candidate, inside a `BEGIN IMMEDIATE`
  transaction re-read `ai_providers.secret_ref`, skip if it equals the candidate, skip if the credential
  was written within a safety window (e.g. 10 minutes, protects an in-flight replacement whose
  activation has not committed), else delete it. Result `{deleted, skipped_recent, skipped_active,
  failed}`. Never touches the active credential; never auto-runs.
* The worker therefore gains credential **delete** use for this one job; document it. The API and
  worker are serialized by the per-candidate DB re-check plus the age window (key writes happen only in
  the API, and activation commits immediately after the write).
* `active_missing` is surfaced as "key missing — add the key again"; it is not auto-repaired.
* Replace the current identifier-free warnings in `AIAdmin.set_key` with a structured log line
  `state=<cleanup_state> provider=<id>` (still no references), and mention `credential_report` in the
  503/500 messages where cleanup is pending.

**API (additive):** `GET /api/v1/ai/credentials` → report; `POST /api/v1/ai/credentials/cleanup`
`{provider_id}` → `202` job; `ProviderOut` may gain `key_present: bool | null` (null when the store is
unavailable).

**Files:** `backend/app/ai/secrets.py`, `tests/ai/fakes.py`, `backend/app/ai/admin.py`,
`backend/app/jobs/ai_jobs.py`, `jobs/catalog.py`, `api/ai.py`, tests (`test_secrets.py`,
`test_ai_management.py`, Windows integration test extended for `CredEnumerate` with throwaway targets).

**Tests:** each pending state produced via `InMemorySecretStore.fail_next` → report shows the right
counts; cleanup deletes only orphans older than the window; active credential survives even when it is
also "old" by timestamp; a credential written inside the window is skipped; concurrent replacement
simulated by activating a candidate between report and delete → skipped; store unavailable → job fails
safely; no target/opaque ID/key in API responses, job payload/result/logs, or app logs; Windows opt-in
integration: enumerate, filter, delete only throwaway targets.

**Acceptance:** an operator can see and resolve every cleanup-pending state with one explicit action;
the active credential can never be deleted by cleanup; all outcomes are visible in job logs.
**Risks:** `CredEnumerate` behaviour/permissions (verify with the integration test); clock skew on
`LastWritten` (use a generous window); deleting a credential another studio installation shares under
the same user (target prefix is per app, not per DATA_ROOT — document; consider including a per-install
ID in future target names, which would be a format change and is **not** proposed here).
**Complexity:** M (≈ 2 days).

### 8.5 Frontend updates

* **Models tab:** "Check availability" per registered, enabled model of an enabled provider with a key;
  shows the `ai.model_check` job like the connection test (status, cancel, "Run a new check"); shows
  `last_validated_at`; explains `available` ≠ free/quota/privacy tier; OpenRouter shows "cannot be verified
  without generation" if 8.3 resolves that way. Selecting a default stays as is; `usable` becomes true only
  after a successful check.
* **Providers tab:** connection-test outcome copy driven by `last_test_error_code` after refresh (not by
  parsing job error text); cancelled test explains "cancelled — previous result kept"; timeout explains
  "remote outcome unknown, may be billed if the provider counts metadata calls"; a credential panel shows
  `orphaned`/`active_missing` counts and a confirmed "Clean up unused credentials" action (job).
* **Not changed:** no parallel job system (reuse `useJob`/`useCancelJob`), no automatic tests/checks, key
  handling unchanged.
* **Files:** `frontend/src/api/aiQueries.ts`, `api/client.ts` (types), `pages/ai/ModelsPage.tsx`,
  `ProvidersPage.tsx`, `ai.test.tsx`, `schema.d.ts`.
* **Tests:** model check start/poll/success/unavailable/inconclusive/cancel; restrictions (no key,
  disabled); cleanup confirmation and result; no secret identifiers rendered; existing tests pass.
* **Complexity:** M (≈ 1–1.5 days).

### 8.6 Release verification and documentation (blocker)

* **Full gate, once at the end:** `scripts/check.ps1` (backend suite, OpenAPI → `schema.d.ts` freshness,
  `tsc -b --noEmit`, ESLint, Vitest) plus `npm run build`.
* **Migrations:** from a real M1-era database (head `0002`) and from `0003`: `python -m app db upgrade`
  with verified backup, row/index preservation, fresh-vs-upgraded parity at `0004`; downgrade `0004 →
  0003` refused with model-less rows and succeeds without them; `0004 → 0002 → head` round-trip on a
  copy. Startup refuses a non-head schema.
* **Startup robustness:** API and worker start with no provider configured, with the Credential Manager
  unavailable (fail-closed per call, health OK), and with a provider unreachable.
* **End-to-end mocked workflow (new test):** enable Gemini → save key → provider test job → model check job
  → set default → a test-only handler generates through the gateway → ledger shows three rows
  (`provider_test`, `model_check`, generation) with correct NULLs → usage summary per currency.
* **Secret-leak scans (canary keys):** after the end-to-end test, scan the SQLite file bytes, WAL, every
  backup file, the logs folder, all job payload/result/error/log rows, every API response body, OpenAPI
  document and diagnostics output for the canary and for any `GTA6MediaStudio:ai:v1:` target string.
* **Security review checklist:** no CORS, Host/Origin/token per AI route (existing parametrized test
  extended to new routes), JSON-only writes, validation errors without `input`/`ctx` on new routes,
  `no-store` on key/credential routes, OpenRouter privacy constant pinned, no redirects/retries/
  `trust_env`, `no_real_network` fixture active.
* **Windows-specific:** run `STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1` integration test (round trip,
  replace, delete, enumerate) and the existing opt-in Job Object smoke tests; record results.
* **Docs:** `docs/ARCHITECTURE.md` M2 section (gateway, ledger, availability semantics, credential
  cleanup); M2 operations notes (backup/restore does not include Credential Manager keys — re-enter keys
  after restoring on another machine; availability resets on key change); spec status; Batch 8 report;
  M2 release checklist with results.
* **Complexity:** M (≈ 1–2 days including documentation).

### 8.7 Optional — stale `started` ledger rows

A `started` row can remain if terminal persistence failed (`GatewayAccountingError`) or the worker died.
Optional explicit admin action (job) marks `started` rows older than the job lease whose job is terminal as
`unknown` with `completed_at`, never `succeeded`/`failed`, never inventing usage. Not automatic.
**Complexity:** S.

### 8.8 Optional (recommend deferring) — generation-backed model check

Only if 8.3 shows OpenRouter cannot be verified from metadata. Requires `confirm_possible_charge: true`
in the request, UI disclosure that it may bill or consume free quota, a fixed minimal prompt with a small
`max_output_tokens`, OpenRouter privacy preferences unchanged, one ledger row with real usage if reported,
never automatic, never for every model at once. Needs product approval before implementation.

### 8.9 Optional (recommend deferring) — live smoke test

A separately named, opt-in test using a user-provided key from Credential Manager, excluded from CI and
from `scripts/check.ps1`, metadata endpoints only. Needs explicit approval.

## 5. Proposed API changes (all additive; none implemented)

| Change | Sub-batch |
|---|---|
| `POST /api/v1/ai/models/check` `{model_id}` → 202 job | 8.2 |
| `ModelOut.last_validated_at` | 8.2 |
| `GET /api/v1/ai/credentials` (counts only) | 8.4 |
| `POST /api/v1/ai/credentials/cleanup` `{provider_id}` → 202 job | 8.4 |
| `ProviderOut.key_present` (optional) | 8.4 |
| New job types `ai.model_check`, `ai.credential_cleanup` (not user-startable via `/api/v1/jobs`) | 8.2, 8.4 |

Existing endpoints keep their shapes; `schema.d.ts` is regenerated through the established workflow.

## 6. Migration impact

* **None required.** `availability`, `last_validated_at` already exist; `ai_usage` accepts
  `purpose='model_check'` with a real model; cleanup state is derived, not stored.
* Behavioural data change: key replace/remove resets availability of that provider's models to
  `unknown` (an `UPDATE` in the admin service, not a migration).
* Optional `0005` only if the product later wants durable per-model check error codes or a cleanup audit
  table; not proposed for Batch 8.
* M1 data and job behaviour are untouched; head remains `0004`.

## 7. Security considerations

* Credentials: still only through `SecretStore`; the new `list_references` returns metadata only; cleanup
  never deletes the DB-referenced credential (transactional re-check + age window); targets and opaque IDs
  never leave the backend.
* Provider calls: metadata endpoints only in mandatory scope; no prompts; one ledger row per outbound
  attempt; no retries, no fallback, no background probing; OpenRouter privacy preferences unchanged.
* Availability claims are evidence-based and invalidated when the key changes; a key test never implies
  model availability.
* Jobs carry only IDs and bounded timeouts; results carry counts/statuses only.
* Local API controls unchanged; new routes covered by the existing auth/origin tests and the
  validation-error input stripping.

## 8. Test plan (summary)

* Backend unit/contract: 8.1 race tests; Gemini/OpenRouter `check_model` mocked transports; gateway
  `check_model` ledgering; manager resolution; admin invalidation; SecretStore enumeration and fake.
* Backend integration: JobRunner-driven `ai.model_check` and `ai.credential_cleanup` (success, failure,
  inconclusive, cancel, key change during run); end-to-end mocked workflow; migrations; startup without
  configuration/store/network.
* Frontend: Vitest for model check, credential cleanup, outcome copy; regenerated types; lint; build.
* Security: canary scans across DB/WAL/backups/logs/jobs/API/OpenAPI/diagnostics; auth/origin
  parametrized over all AI routes.
* Windows: opt-in Credential Manager integration (incl. `CredEnumerate`), opt-in Job Object smoke.
* No real or paid API calls anywhere; `no_real_network` stays autouse.

## 9. Acceptance criteria for Batch 8

1. A cancelled `ai.provider_test`/`ai.model_check` never records provider status/availability written
   after cancellation was requested (deterministic tests).
2. A Gemini model becomes `available` only via an explicit, ledgered metadata check; OpenRouter models
   become `available` only if their privacy eligibility is verifiable from metadata, else stay `unknown`
   with a stated reason.
3. Key changes reset availability evidence; no automatic checks exist.
4. Every cleanup-pending state is reportable and resolvable by an explicit job that cannot delete the
   active credential; no secret identifiers are exposed.
5. Full `scripts/check.ps1` passes once at the end; schema/types fresh; migrations verified up/down;
   Windows integration test results recorded.
6. Leak scans find no canary key or credential target anywhere.
7. M2 acceptance criteria (spec §18) re-checked and recorded in the Batch 8 report.

## 10. Explicit non-goals

M3 features (projects, research, scripts, agents, Google ADK), new providers or adapters, streaming,
embeddings, failover, budget enforcement, automatic/background probing or model refresh, rewriting curated
limits or defaults from provider metadata, generation-backed checks without separate approval, live API
tests in CI, a second queue/worker, new migrations (unless separately approved), frontend redesign,
desktop packaging, and any change to `main`.

## 11. Estimated complexity

| Sub-batch | Size | Estimate |
|---|---|---|
| 8.1 race fix | S | 0.5 day |
| 8.2 model check + Gemini | M | 2 days |
| 8.3 OpenRouter availability | S–M | 0.5–1.5 days (docs-dependent) |
| 8.4 credential cleanup | M | 2 days |
| 8.5 frontend | M | 1–1.5 days |
| 8.6 release gate + docs | M | 1–2 days |
| **Mandatory total** | | **≈ 7–9.5 days** |
| 8.7 / 8.8 / 8.9 optional | S / M / S | deferred |

## 12. Main risks

* **Availability semantics:** metadata "listed" ≠ quota, tier or privacy eligibility; must be stated in API
  and UI copy, or users will read `available` as "free and private".
* **OpenRouter verifiability:** if documentation does not expose endpoint data policies, OpenRouter cannot
  generate in M2 without a generation-backed (possibly billed) check — a product decision.
* **Cleanup safety:** enumerating and deleting Credential Manager entries is the only destructive new
  operation; correctness rests on the transactional re-check, the age window and strict target parsing.
* **Cross-process key operations:** cleanup runs in the worker while key writes run in the API; the design
  relies on the DB re-check plus the age window rather than an in-process lock.
* **Scope creep into M3:** task routing, privacy tiers and budget gates belong to the M3 blueprint, not
  Batch 8.
