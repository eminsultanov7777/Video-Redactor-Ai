# M2 Batch 8 — Implementation Report

Batch 8 is implemented in sub-batches (see `M2_BATCH_8_IMPLEMENTATION_PLAN.md`). This report gains one
section per sub-batch. **M2 is not released:** release gates G1 (cross-session lock evidence) and G2 (independent audit) are open, and 8.3 is evidence-gated.

| Sub-batch | Status | Commit |
|---|---|---|
| 8.1 Provider-test cancellation race | Done | `3b932607e3fee63e54e0a0b28683108c68bc27a9` |
| 8.2 Gemini model availability check | Done; audit findings M1/M2 remediated (see the remediation section) | `29effbe7e5b5fdbb8804ae9e0df45377d679d0af`, remediation in the commit that adds that section |
| 8.3 OpenRouter availability | Resolved as a documented limitation; no check implemented | `57a11b95fe4c70d5641bfeb1e13b910a84c6b1ec` |
| 8.4 Credential cleanup | Done; namespace hardening and canonical installation ownership added; awaiting independent audit | `2ff07c2`, `2b0f57b`, ownership in the commit that adds that section |
| 8.5 Frontend | Done; awaiting independent audit | the commit that adds the 8.5 section |
| 8.6 Release hardening | Done except release gates G1 (cross-session evidence) and G2 (audit) — see `M2_RELEASE_CHECKLIST.md` | the commit that adds the 8.6 section |

## 8.1 — Provider-test cancellation race

Summarised in the plan's 8.1 status. `_record_status` refuses to write inside its transaction when
`jobs.cancel_requested = 1`. Tests are in `backend/tests/ai/test_provider_test_cancellation.py`.

## 8.2 — Gemini model availability check

**Starting commit:** `3b932607e3fee63e54e0a0b28683108c68bc27a9`.

### What was built

* **Adapter** (`backend/app/ai/adapters/gemini.py`): `check_model()` sends
  `GET https://generativelanguage.googleapis.com/v1beta/models/{code}` with the key in `x-goog-api-key`.
  It sends no body and no prompt, and has no query string. It uses the existing HTTP policy: no redirects,
  no retries, `trust_env=False`, bounded time and size.
  * `available`: the response `name` is `models/{code}` (a `-version` suffix is accepted) and
    `supportedGenerationMethods` contains `generateContent`.
  * `unavailable`: the same model without `generateContent`, or HTTP 404. The 404 body is not read.
  * Inconclusive (`ProviderError` with the existing categories): a malformed or unexpected body, a
    different model name, 401/403/429/5xx, timeout, connection failure, redirect or oversized body.
  * Curated limits and the default model are never rewritten.
* **Contracts:**
  * `ModelAvailability(model_id, available, provider_request_id)` in `contracts.py`.
  * An optional `ModelAvailabilityChecker` protocol, plus `ModelGateway.check_model` in `adapters/base.py`.
  * OpenRouter does not implement the protocol, so its models are refused (8.3).
* **Gateway** (`gateway.py`):
  * `check_model(reference, attribution, timeout_seconds)` requires purpose `model_check`.
  * It resolves through the new `ProviderManager.resolve_for_model_check`: an enabled, registered model
    of an enabled provider with a key, whatever its current availability.
  * The probe sequence (credential → `started` row → one adapter call → one terminal outcome) is now one
    shared `_ledgered_probe`, used by `test_provider` too. Behaviour is unchanged; the existing tests pass.
* **Ledger** (`ledger.py`): `begin_model_check` records `purpose='model_check'` with the real `model_id`
  and no price snapshot. Usage and cost are `unavailable`, and the tokens, cost and currency are NULL. The
  0004 CHECK already permits this, so there is no migration.
* **Job** (`backend/app/jobs/ai_jobs.py`, registered in `catalog.py`): `ai.model_check`.
  * Light job, `RetryPolicy.FAIL`, one attempt, not user-startable via `/api/v1/jobs`.
  * The payload is `{model_id, timeout_seconds}` only (0 < timeout ≤ 120, default 30).
  * A definite answer is written to `ai_models.availability` and `last_validated_at` only inside a
    transaction that re-checks that the job was not asked to cancel and that the provider's key reference
    is still the one that was checked (the 8.1 pattern).
  * An inconclusive check changes nothing and fails the job with `model check failed (<category>): …`.
  * A key change during the check gives `recorded: false`.
* **Admin/API:**
  * `POST /api/v1/ai/models/check` `{model_id}` → `202 {job_id, status, status_url}`. It returns `404` for
    an unknown model, `409` for a provider that is unsupported or disabled, a missing key or a disabled
    model, and `422` for invalid input.
  * `ModelOut.last_validated_at` was added.
  * Replacing or removing a provider's key resets all of that provider's models to `unknown` and
    `last_validated_at = NULL`, in the same transaction as the key-reference change.
* **Generated types:** `frontend/src/api/schema.d.ts` was regenerated through the standard workflow. This
  is a generated contract file; no frontend UI code changed.

### Files

`backend/app/ai/adapters/base.py`, `adapters/gemini.py`, `admin.py`, `contracts.py`, `gateway.py`,
`ledger.py`, `manager.py`, `backend/app/api/ai.py`, `backend/app/jobs/ai_jobs.py`, `jobs/catalog.py`,
`frontend/src/api/schema.d.ts` (generated), new `backend/tests/ai/test_model_check.py`; docs:
`M2_AI_PROVIDER_GATEWAY_SPEC.md`, `M2_BATCH_8_IMPLEMENTATION_PLAN.md`, this report.

### Tests

The 36 tests in `backend/tests/ai/test_model_check.py` cover:

* **Adapter:** available, versioned name, unavailable (no `generateContent`, 404), nine malformed
  responses, and six provider errors (no key or raw body in errors, no exception chain). Only Gemini
  implements the checker.
* **Jobs (through the real JobRunner):**
  * a success marks only that model available, with the exact ledger row and request;
  * the gateway's generation gate opens for that model only;
  * a provider connectivity test never changes availability;
  * a 404 marks the model unavailable;
  * malformed, timeout and authentication failures leave a previous `available` unchanged, with one
    request and no retry;
  * cancelling in flight changes nothing and records a `cancelled` ledger row;
  * a deterministic cancel-before-write test (the 8.1 pattern);
  * a key replaced during the check means the answer is not recorded.
* **Key changes:** replacing or removing a key resets only that provider's models.
* **API and contracts:** API validation and refusals (including OpenRouter `409`, the generic jobs
  endpoint, auth), a disabled model, payload bounds and no key in errors, the ledger purpose guard, the
  gateway refusing a wrong purpose before any request or ledger row, and no automatic check on a key change.

Full `scripts/check.ps1`: **all checks passed** (backend 593 passed, 7 skipped: the opt-in Windows
Credential Manager and Job Object tests and one symlink test that needs privileges; API contract current;
frontend type check, lint and 34 tests).

### Security considerations

* The credential is read from the SecretStore only in the worker, inside the probe. It never appears in a
  job payload, result, log, error, ledger row or API response; the tests scan every table and the logs.
* The request is a metadata-only GET with no prompt, so no content is sent to Google and the free-tier
  data-use terms are not engaged.
* There is one ledger row per outbound attempt; checks refused before dispatch (wrong purpose, missing
  configuration) make no request and write no row.
* There are no automatic, background or retried checks, and enabling a provider or saving a key starts none.
* The OpenRouter privacy preferences are untouched, and OpenRouter checks are refused.
* Availability evidence is tied to the key: it is cleared on key replacement or removal and never inferred
  from a connectivity test.

### Remaining limitations

* `available` means "Gemini's metadata lists the model for `generateContent` for this key". It does not
  prove quota, paid or free tier, or privacy terms. The UI copy for this is part of 8.5.
* HTTP 403 is inconclusive by design, so a model forbidden to a project stays at its previous value.
* Google's reference does not state whether `models.get` is billed or which status an unknown model returns.
  404 is assumed to mean "not found", which matches Google's error conventions but has not been verified live
  (no live calls are allowed).
* OpenRouter models cannot become `available` yet (8.3). There is no UI for model checks yet (8.5).
* Release verification (8.6) has not been done; M2 is not release-complete.

No real or paid provider calls were made. The three pre-existing `.patch` files were preserved, and `main`
was not modified.

## 8.3 — OpenRouter model availability

**Starting commit:** `29effbe7e5b5fdbb8804ae9e0df45377d679d0af`. **Outcome:** no availability check was
implemented. This is the fallback path the task required when the documentation cannot establish usability
under our privacy restrictions. OpenRouter models keep `availability = "unknown"`, so the gateway still
refuses OpenRouter generation. `POST /api/v1/ai/models/check` refuses OpenRouter models with `409` before
any credential is read or any request is sent. The adapter's `PROVIDER_PREFERENCES`
(`allow_fallbacks: false`, `require_parameters: true`, `data_collection: "deny"`, `zdr: true`) are unchanged.

### Question

Can we show, without a generation request, that a request carrying our mandatory preferences will be
served for a given model? Under those preferences OpenRouter may route only to ZDR endpoints that do not
collect data and that support every parameter we send, and it does not fall back.

### What the official documentation provides (read 2026-11-21)

Pages: the API reference for `GET /api/v1/models/{author}/{slug}/endpoints`, `GET /api/v1/endpoints/zdr`,
`GET /api/v1/models` and `GET /api/v1/models/user`; the Zero Data Retention guide; the Provider Logging
(privacy) guide; and the Provider Routing guide.

* `GET /api/v1/models/{author}/{slug}/endpoints` lists a model's endpoints with `provider_name`,
  `supported_parameters`, `status`, uptime and pricing. It has **no** data-policy, training, retention or
  ZDR field.
* `GET /api/v1/endpoints/zdr` lists endpoints "eligible when ZDR is enforced". Each record adds a
  `safety_retention` boolean. Safety Retention endpoints are used only if the account or guardrail allows
  Safety Retention.
* `GET /api/v1/models?zdr=true` "filters the catalog only; it doesn't restrict routing".
* `GET /api/v1/models/user` (authenticated) reflects workspace guardrails and privacy settings per
  **model**, with no per-endpoint privacy fields.
* `zdr: true` restricts routing to ZDR endpoints (plus Safety Retention endpoints if the account allows
  them). `data_collection: "deny"` means "use only providers which do not collect user data".

### Exactly what is missing

1. **`data_collection: "deny"` has no documented per-endpoint field.** No metadata endpoint states which
   endpoints satisfy it. How it interacts with ZDR and Safety Retention endpoints is not documented.
2. **The ZDR list is not documented as authoritative or account-specific.** It takes no parameters. The
   docs do not say it is the exact set used for routing a `zdr: true` request for this account.
3. **Account and guardrail settings are not exposed per endpoint.** Safety Retention allowance, training
   opt-out, provider allow/deny lists and per-model-group ZDR enforcement can exclude endpoints. No
   documented metadata call returns their per-endpoint effect. `/models/user` is per model and does not
   document whether per-request `zdr` is considered.
4. **`require_parameters` depends on the actual request.** Eligibility depends on the parameters a future
   request sends, such as `max_tokens` and `temperature`. With `allow_fallbacks: false`, the routing guide
   (not fully verified in this research) suggests only the top-ranked eligible provider is tried.
5. **Live state is undefined.** The endpoint `status` codes (0, -1, -2, -3, -5, -10) are not defined, and
   uptime is a point-in-time value.
6. **Identifier matching is undocumented and unverifiable without live calls.** It is not documented how
   our slugs, including `:free` variants such as `nvidia/nemotron-3-ultra-550b-a55b:free`, map to
   `model_id` in endpoint records. It is also not confirmed that an unknown model returns 404.
7. **Billing of the metadata calls is not stated.**

Because of 1–3, even a model listed with a strict-ZDR endpoint cannot be shown to pass our preferences for
this account, so a positive `available` would be a privacy claim we cannot support. A negative-only check
("no ZDR endpoint listed means unavailable") was considered and rejected for now: point 6 means a format
mismatch could mark usable models unavailable, which would also be fabricated evidence. The independent
8.2 audit makes the same argument against negative inference from ambiguous metadata.

### What would unblock it

* Written confirmation from OpenRouter that a request with `zdr: true` and `data_collection: "deny"` will
  route to any endpoint in `/api/v1/endpoints/zdr` with `safety_retention: false`, whatever the account's
  defaults, and how `model_id` matches slugs including variants. A conservative metadata check could then
  return `available` only for that case and `unavailable` for a model with no such endpoint.
* Or an approved, opt-in live smoke test (plan 8.9), to verify response formats and identifier matching.
* Or an approved generation-backed check (plan 8.8) with explicit charge and quota confirmation. This
  batch deliberately did not use one.

### Network activity during research

To read the documentation, the research step fetched official `openrouter.ai/docs` pages. It also made
**one unauthenticated public GET to `https://openrouter.ai/api/v1/endpoints/zdr`** to see the response
format: no API key, no prompt, no generation. No authenticated or paid call was made, and the application
and tests made none. All tests use mocked transports.

### Changes

* `backend/tests/ai/test_model_check.py`: two guard tests.
  * The gateway refuses an OpenRouter `check_model` with `configuration` before reading the credential.
    It makes no request and writes no ledger row, and OpenRouter models stay `unknown` / `NULL`.
  * `PROVIDER_PREFERENCES` is pinned, and `OpenRouterAdapter` has no `check_model`.
* No application code, API contract, migration or frontend change.
* Docs: this section, the plan's 8.3 status and the spec status.

### Independent audit of 8.2 (received during 8.3, not acted on here)

`docs/roadmap/CODEX_M2_BATCH_8_2_AUDIT.md` (untracked, not written by this batch) rates 8.2 "PASS WITH
FINDINGS":

* **M1:** `available` means metadata-confirmed, not generation-confirmed.
* **M2:** every 404 is treated as `unavailable`, even when it is not an explicit model-not-found error.
* **L1:** the version-suffix name match is loose; `baseModelId` is not checked.
* **L2:** a succeeded ledger row can sit on a cancelled job (the probe did complete).

These were outside 8.3's scope. M1 and M2 were remediated afterwards (next section); L1 and L2 remain open.

### Tests

* `tests/ai/test_model_check.py`: **38 passed**.
* Focused regressions: `tests/ai`, `test_jobs_api.py`, `test_api_security.py`, `test_ai_schema.py`,
  `test_ai_migration_0004.py` and `test_db_baseline.py` (results are in the delivery message).

## 8.2 audit remediation (findings M1 and M2)

**Starting commit:** `57a11b95fe4c70d5641bfeb1e13b910a84c6b1ec`. **Source:**
`docs/roadmap/CODEX_M2_BATCH_8_2_AUDIT.md` (verdict PASS WITH FINDINGS; the file is not committed here).
**Ordering note:** the request was to remediate before 8.3. 8.3 had already been pushed as a documentation-only
limitation that changed no application code, so this remediation is applied on top of it.

### M1 — `available` must not imply generation access

* The state machine is unchanged: `unknown` → (explicit metadata check) → `available` / `unavailable`;
  inconclusive leaves the value; a key change resets to `unknown`. Generation still requires `available`.
* The meaning is now stated accurately everywhere:
  * `ModelAvailability` docstring (`contracts.py`) and the Gemini `check_model` docstring;
  * `ModelOut.availability` and `DefaultModelOut.usable` OpenAPI descriptions (`api/ai.py`; types regenerated);
  * the `DefaultModel.usable` comment (`admin.py`).
* UI labels (`frontend/src/pages/ai/ModelsPage.tsx`):
  * `available` → "Listed by provider metadata";
  * `unavailable` → "Not found by provider";
  * the default model's usable state, previously "Ready for generation", is now "Metadata confirmed", with
    the note that generation access, quota and tier are only known when a request is made;
  * the catalog intro explains the same.
* No generation request was added. Quota, free-tier eligibility and generation access are not claimed.

### M2 — distinguish model-not-found 404 from a generic 404

* **Documented structure:** Google's API errors reference shows `{"error": {"code": "<snake_case>", "message": ...}}`
  and lists `model_not_found` ("The specified model was not found") separately from the generic `not_found`
  ("Verify the resource path and parameters"). That reference is framed around the Interactions API; no
  404 body for `models.get` is documented.
* **Implementation** (`gemini.py`): for `models.get` only, a 404 body is read with the existing bounded,
  enum-token-only parser (`error.code` / `error.status` strings and `error.details[].reason`; the message
  text is never used).
  * `unavailable` only if a token is `model_not_found` or `MODEL_NOT_FOUND`.
  * Otherwise the result is inconclusive (`configuration` category). This covers generic `not_found` /
    `NOT_FOUND`, messages that merely say "not found", lookalike tokens, a non-object `error`, HTML,
    empty and oversized bodies. The previous availability is preserved.
* **Consequence (documented honestly):** if Gemini's v1beta `models.get` returns only the generic
  `NOT_FOUND` for unknown models, those models now stay at their previous value instead of becoming
  `unavailable`. That is the conservative outcome the audit asked for.

### Protections kept

These are unchanged and still covered by the existing tests:

* the M1 JobRunner, with one attempt, no retry and no automatic or background checks;
* the transactional cancellation and key-replacement guards;
* one ledger row per outbound attempt; the generic-404 test asserts one `failed` / `configuration` row
  with NULL tokens, cost and currency;
* the SecretStore handling, OpenRouter's privacy preferences and the `no_real_network` fixture.

### Files

`backend/app/ai/adapters/gemini.py`, `backend/app/ai/contracts.py`, `backend/app/api/ai.py`,
`backend/app/ai/admin.py`, `backend/tests/ai/test_model_check.py`, `frontend/src/pages/ai/ModelsPage.tsx`,
`frontend/src/pages/ai/ai.test.tsx`, `frontend/src/api/schema.d.ts` (regenerated), and the docs (spec,
plan, this report).

### Tests

* **New backend tests:**
  * three explicit model-not-found 404 body shapes, which give `unavailable`;
  * nine generic, ambiguous or malformed 404 bodies, which are inconclusive, with no raw text in errors
    and no exception chain;
  * a job-level test: a generic 404 keeps a previous `available`, writes one NULL-usage ledger row, and
    no raw body reaches the database or logs.
* **New frontend test:** the labels do not claim generation access.
* `tests/ai/test_model_check.py`: **51 passed**.
* Full `scripts/check.ps1`: **all checks passed**. Backend 608 passed, 7 skipped (the opt-in Windows
  Credential Manager and Job Object tests, and one symlink test that needs privileges). The API contract
  is current. The frontend type check and lint passed, and 35 frontend tests passed.

### Remaining limitations

* **L1:** the name check accepts any `models/{code}-…` suffix; `baseModelId` is not checked.
* **L2:** a `succeeded` ledger row can sit on a cancelled job if the cancel lands after the response.
  This is intended (the ledger records the real HTTP attempt), but it is not yet asserted by a test.
* Whether Gemini `models.get` ever returns `model_not_found` is undocumented and cannot be verified without
  live calls. Unknown models may therefore never become `unavailable`.
* Whether `models.get` is billed or has its own quota is not documented.
* The broader UI copy for model checks (8.5), credential cleanup (8.4) and the release gate (8.6) are open.

No real or paid provider calls were made (the research read Google documentation pages only). The three
`.patch` files were preserved, `main` was not modified, and the untracked `docs/research/` and Codex audit
files were not committed.

## 8.2 terminology correction (unavailable ≠ not found)

**Starting commit:** `a446f2f6dfd996f90614a9516aa8ed707cfcb54d`. **Finding (Codex):** Gemini can return a
model whose metadata does not list `generateContent`. That model was stored as `unavailable` and labelled
"Not found by provider", which is wrong because the model exists.

**Change (minimal, no new stored state or migration):**

* `ModelAvailability` gains `reason`: `not_found` or `no_text_generation`. It is required when the model
  is unavailable and must be absent when available (validated).
* The Gemini adapter returns:
  * `no_text_generation` for a listed model without `generateContent`;
  * `not_found` only for a 404 with an explicit model-not-found code (unchanged rule).
* The `ai.model_check` result carries `reason`, and the job log names the specific case: "exists but its
  metadata does not offer text generation" or "the provider reported … as not found".
* `ai_models.availability` still stores only `unavailable`, which now uniformly means not available for
  text generation.
* The `ModelOut.availability` API description says so and points to the job result's `reason`. Types were
  regenerated.
* UI: the `unavailable` label is now "Not available for text generation", and the catalog intro explains
  that the check's job shows which case applied.
* Unchanged:
  * generation eligibility, which still requires `available`;
  * the cancellation, key-replacement and ledger behaviour (one row, NULL usage and cost);
  * the OpenRouter adapter and the privacy preferences.

**Files:** `backend/app/ai/contracts.py`, `backend/app/ai/adapters/gemini.py`,
`backend/app/jobs/ai_jobs.py`, `backend/app/api/ai.py`, `backend/tests/ai/test_model_check.py`,
`frontend/src/pages/ai/ModelsPage.tsx`, `frontend/src/pages/ai/ai.test.tsx`, `frontend/src/api/schema.d.ts`
(regenerated), docs (spec, plan, this report).

**Tests:**

* Adapter: a listed model without `generateContent` gives `no_text_generation`, and an explicit 404 gives
  `not_found`.
* Contract: `reason` must match the availability.
* Jobs: the not-found result, its reason and its log line; the no-text-generation result, its reason, its
  log (no "not found" wording) and its ledger row.
* UI: the label says "Not available for text generation", never "not found by provider".
* Focused runs: model check, provider-test cancellation and contracts, **85 passed**.
* Full `scripts/check.ps1`: **all checks passed**. Backend 610 passed, 7 skipped (opt-in Windows tests and
  one symlink test that needs privileges). The API contract is current; the frontend type check, lint and
  36 frontend tests passed.

**Limitation:** the stored state does not keep the reason, so the model list shows only "Not available
for text generation". The specific reason is in the check's job result and log. Keeping it in the list
would need a new column (a migration), which was deliberately not added.

## 8.2 result-invariant remediation (Codex latest audit, medium)

**Starting commit:** `e347cceba2f260f531a86e0c010faf20da2ddcc5`.

**Finding:** the `ai.model_check` job result (`ModelCheckResult`) did not enforce the invariant that
`ModelAvailability` already enforces.

**Change:** `ModelCheckResult` (`backend/app/jobs/ai_jobs.py`) now has a model validator. An `unavailable`
result requires `reason` to be `not_found` or `no_text_generation`, and an `available` result must have no
reason. If a handler returned an inconsistent result, the M1 runner would already fail the job, because
handler results are validated against the job's strict result model.

**API contract (unchanged, now stated explicitly in the spec):** `GET /api/v1/ai/models` exposes only the
generic `availability`. The specific reason appears only in the model-check job result and its log. There
is no migration, no new stored state, and no OpenRouter change.

**Files:** `backend/app/jobs/ai_jobs.py`, `backend/tests/ai/test_model_check.py`,
`docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md`, and this report.

**Tests:** three valid combinations are accepted. Five invalid combinations are rejected: unavailable with
no reason, unavailable with `None`, available with either reason, and an unknown reason. Focused run (model
check and provider-test cancellation): **65 passed**. Full `scripts/check.ps1`: **all checks passed**. The
backend had 618 passed and 7 skipped (opt-in Windows tests and one symlink test that needs privileges). The
API contract is current. The frontend type check and lint passed, and the frontend tests had 36 passed.

## 8.2 result-immutability hardening (Codex audit of `3c0f770`, P2)

**Starting commit:** `3c0f770e86b615d8696af106a8c0542e1dac2daf`.

**Finding:** `ModelCheckResult` checked the availability/reason invariant only at construction. The model
was mutable, so a handler could turn a valid result into an invalid one (for example `available` with no
reason into `available` + `not_found`). The JobRunner checked only the result's type before storing it.

**Change:**

* `ModelCheckResult` is now `frozen=True`, the convention already used by `app/ai/contracts.py` and
  `app/ai/secrets.py`. Assigning a field after construction raises a `ValidationError`. Constructor
  validation is unchanged.
* `JobRunner._finish_success` (`backend/app/jobs/runtime.py`) revalidates the result against the job type's
  `result_model` before storing it. Freezing alone does not cover `model_construct` or
  `model_copy(update=...)`, which skip validation. An invalid result fails the job with
  `handler returned an invalid <Model> (<fields>)`. The message names the fields, never the values. A valid
  result is stored exactly as before. This applies to every job type, and valid results are unaffected.

**Unchanged:** availability semantics, the API contract (no OpenAPI or `schema.d.ts` change), cancellation,
key-replacement, ledger behaviour, OpenRouter. There is no migration.

**Files:** `backend/app/jobs/ai_jobs.py`, `backend/app/jobs/runtime.py`, `backend/tests/ai/test_model_check.py`,
and this report.

**Tests:**

* Field assignment is rejected for `reason`, `availability` and `recorded`, and the result keeps its values.
* At runner level, a handler returning `model_copy(update={"reason": "not_found"})` of a valid `available`
  result ends `failed` with no stored result. A valid `unavailable` + `no_text_generation` result in the same
  run is stored unchanged. This test fails against the previous runner.
* Focused run (model check, job runtime, provider-test cancellation, job handlers): **92 passed**.
* Full `scripts/check.ps1`: **all checks passed**. Backend 622 passed, 7 skipped (opt-in Windows tests and one
  symlink test that needs privileges). API contract current. Frontend type check and lint passed, and the
  frontend tests had 36 passed.

## 8.4 — Credential inventory and explicit cleanup

**Starting commit:** `1024d0870c0cf6aa5e77275c4917ad747f2d8434`. No migration.

### Runtime regression test first (Codex P2 on `1024d08`)

`tests/test_job_runtime.py::test_malformed_handler_output_fails_the_job_and_the_worker_keeps_running`: a
handler returns a right-typed but malformed result (`model_construct`). The job ends `failed` with no stored
result, the error names the field and never the value, and the same worker then runs a valid job to
`succeeded`. The runner's revalidation now serializes with `warnings=False`, because Pydantic's serializer
warning printed the malformed value to stderr. The test asserts that no warning carries it.

### What was built

* **`SecretStore.list_references()`** (`app/ai/secrets.py`). The Windows backend calls
  `CredEnumerate("GTA6MediaStudio:ai:v1:*", 0)` and returns a `SecretListing`:
  * `StoredReference(reference, last_written_at)` for each Generic credential whose target is exactly
    `{prefix}:{provider}:{32 lowercase hex}`. `parse_target` must round-trip exactly.
  * The count of other targets under the prefix (`unrecognized`). These are never parsed further or deleted.
  * Credential blobs are dropped immediately. `ERROR_NOT_FOUND` means an empty listing. Any other failure
    raises a sanitized `SecretStoreOperationError`.
  * `LastWritten` is normalized to UTC. A missing or unusable time becomes `None`.
  * The test fake (`InMemorySecretStore`) implements the same method.
* **Inventory** (`app/ai/credentials.py`, `AIAdmin.credential_report`, `GET /api/v1/ai/credentials`). The
  endpoint is read-only and sends `no-store`. It compares the store with `ai_providers.secret_ref`. For each
  registered provider it reports:
  * `active`: `none`, `present` or `missing`. `missing` means "add the key again" and is not auto-repaired.
  * `unused`: credentials that are not the configured key.
  * `unused_recent`: of those, the ones cleanup would skip.
  * `oldest_unused_written_at`.

  Globally it reports `unregistered_provider` and `unrecognized`. The response holds counts and timestamps
  only, never a value, target name or opaque reference. If the store is unavailable it returns `503`; if the
  store fails it returns `500`.
* **Explicit cleanup** (`POST /api/v1/ai/credentials/cleanup` with `{"provider_id": ..., "confirm": true}`
  returns `202` and a job). Without `confirm: true` the request is refused with `422`; an unregistered
  provider gets `404`. The `ai.credential_cleanup` job is light, `RetryPolicy.FAIL`, one attempt, and not
  startable through `/api/v1/jobs`. For each candidate of that one provider, `delete_unused_credentials` does
  this:
  1. A credential written less than `CLEANUP_MIN_AGE` (10 minutes) ago, or at an unknown time, is kept
     (`skipped_recent`). This protects a key replacement whose activation has not committed yet.
  2. Otherwise, inside `BEGIN IMMEDIATE`, it stops if the job has a cancel request. It re-reads the active
     reference, keeps the credential if it is now active (`skipped_active`), and else deletes it **while the
     write lock is held**, so a key activation cannot commit between the check and the delete. The deletion
     is a single local OS call.
  3. A store failure on one deletion is counted (`failed`) and the cleanup continues. Running the job again
     retries it.

  The result is `{provider_id, deleted, skipped_recent, skipped_active, failed}` (a frozen model). The job
  log gets a one-line summary. The worker gets the store through the gateway's existing `secret_store()`;
  there is no new store, backend or fallback.
* **Structured warnings** in `AIAdmin.set_key` now say `state=<cleanup state> provider=<id>` and point to the
  credential report. They still contain no reference.

### Never deleted

* The configured key, even when its write time is old.
* Another provider's credentials.
* Credentials of provider IDs this installation does not register.
* Unrecognized targets.
* Recent credentials, and credentials whose write time is unknown.

Discovery never deletes anything.

### Unchanged

Key replacement (`SecretLifecycle`, compare-and-set activation), provider-test and model-check protections,
OpenRouter privacy preferences, availability semantics and ledger behaviour are unchanged. No provider
request is made.

### Files

* `backend/app/ai/secrets.py`, `backend/app/ai/credentials.py` (new), `backend/app/ai/admin.py`
* `backend/app/jobs/ai_jobs.py`, `backend/app/jobs/catalog.py`, `backend/app/jobs/runtime.py`
  (`warnings=False`), `backend/app/api/ai.py`
* `frontend/src/api/schema.d.ts` (regenerated; no UI change, which belongs to 8.5)
* Tests: `backend/tests/ai/fakes.py`, `test_secrets.py`, `test_credential_cleanup.py` (new),
  `test_ai_management.py` (route security list), `test_windows_secret_store_integration.py`, and
  `backend/tests/test_job_runtime.py`

### Tests

* **Windows backend with a fake `win32cred`:** exact target parsing (13 malformed forms rejected), naive and
  aware `LastWritten` normalized to UTC, missing time becomes `None`, wrong-format and non-Generic targets
  counted as unrecognized, no-match is empty, failures sanitized with no canary.
* **Report:** empty state; `present`, `missing`, unused, recent, unknown time, other provider, unregistered
  and unrecognized; a failed old-credential deletion appears as unused; discovery deletes nothing; no
  reference, target or key canary in the response; `503` and `500` fail closed; opaque IDs are never matched
  across providers.
* **Cleanup request:** confirmation is required (missing, `false`, wrong type, extra field); unknown or
  invalid provider is refused; no job is created on refusal; the job type is refused through the generic jobs
  endpoint; the token and Host/Origin checks cover both new routes.
* **Cleanup job, real JobRunner:**
  * It deletes only old unused credentials of the requested provider and keeps the active, recent,
    unknown-time, other-provider and unregistered ones.
  * The result counts are exact. Logs, result, error and every SQLite table contain no identifier or canary.
  * A second run deletes nothing (idempotent).
  * A failed deletion is kept and a rerun resolves it.
  * A listing failure, or an unavailable store, fails the job with a fixed message and deletes nothing.
* **Races (direct):**
  * A candidate activated after listing is kept (`skipped_active`).
  * A concurrent `BEGIN IMMEDIATE` attempted at the moment of deletion finds the database locked.
  * A cancel request stops the cleanup before any deletion.
* **Opt-in Windows Credential Manager** (`STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1`, run on this machine
  with throwaway credentials only): **2 passed**. Enumeration found exactly the throwaway targets, with
  timezone-aware UTC write times within two minutes of now (a local-time misreading would be off by the UTC
  offset), no value in the listing, and nothing left after deletion.

### Remaining limitations

* **Shared prefix** (resolved by the namespace hardening below). The target prefix was per application, not per data root. A second studio installation
  under the same Windows user would count this installation's credentials as unused and could delete them
  with an explicit cleanup, and vice versa. Fixing this needs a per-install target format, which is not
  proposed here.
* **Clock dependence.** The safety window relies on the credential's write time and the local clock. An
  unknown time is always kept, but a clock set far into the future could make a fresh credential look old.
* **Uncertain activation.** A credential left by an uncertain activation is either the active one (kept) or,
  after 10 minutes, unused (deletable on request). The report does not say which failure created it.
* **No UI.** The report and cleanup action have no frontend yet; that is Batch 8.5.
* **No `no-store` on errors.** Error responses from the new routes (`404`, `422`, `503`) do not carry
  `Cache-Control: no-store`, the same as the existing AI routes. They contain no credential data.

## 8.4 hardening — per-installation credential namespace

**Starting commit:** `2ff07c2ea7e8b68d4cdf1010709666929887c741`. No migration. The stored `secret_ref` format is
unchanged.

**Problem:** every installation used the shared target prefix `GTA6MediaStudio:ai:v1:`. Two installations with
different data roots under the same Windows user enumerated each other's credentials. A cleanup in one could
delete a key the other was using.

### Design

* **Namespace.** Each installation has a credential namespace: 32 random lowercase hex characters.
  * It is stored in its own database, in the existing `settings` table under `ai.credential_namespace`, as a
    JSON string. It is not a secret.
  * `credential_namespace(database)` creates it on first use with `INSERT … ON CONFLICT DO NOTHING` and reads
    it back in the same `BEGIN IMMEDIATE` transaction, so the API and worker always agree.
  * It is never regenerated or overwritten. A malformed stored value fails closed
    (`SecretStoreUnavailableError`).
  * It travels with the database, so backups and restores keep it.
* **Target format.** New credentials are written to `GTA6MediaStudio:ai:v2:{namespace}:{provider}:{hex}`.
  * `WindowsCredentialManagerSecretStore(namespace)` and `create_secret_store(namespace)` now require the
    namespace. `create_ai_runtime` passes this installation's namespace. The gateway no longer has an implicit
    default store factory.
* **Enumeration.** `list_references()` enumerates `…:v2:{namespace}:*`, so another installation's
  credentials are never listed. It also enumerates `…:v1:*` (legacy) and returns those separately in
  `SecretListing.legacy`. Malformed targets under either prefix are counted as `unrecognized`.
* **Legacy compatibility** (the shared v1 format):
  * `get` and `contains` fall back to the legacy target, so a key configured before this change keeps working.
  * `delete` (used only for the configured or previous key, during an explicit key replacement or removal)
    removes the namespaced and the legacy target for that reference, as before.
  * The new `delete_owned` removes only the namespaced target. Cleanup uses only `delete_owned`.
  * Nothing is migrated or deleted automatically.
* **Inventory.**
  * A legacy credential that is this installation's configured key counts as `active: present`, with
    `active_legacy: true`.
  * Every other legacy credential counts as `legacy_uncertain` and is never a cleanup candidate.
  * `unused_recent` (known time inside the window) and `unused_unknown_time` are now separate.
    `unused_cleanable` says what an explicit cleanup would delete now.
  * The job result gains `skipped_unknown_time`.

### Why no stop for a proposal

The change adds a new target format with read compatibility for the old one. The database is unchanged (no
migration, `secret_ref` stays 32 hex characters), existing keys keep working, and nothing is rewritten. It
is therefore not a breaking credential format change.

### Tests

* **Two `WindowsCredentialManagerSecretStore` instances with different namespaces on one fake
  `win32cred`:**
  * Neither enumerates the other; there are not even unrecognized counts.
  * Neither can read the other's credentials, or delete them with `delete` or `delete_owned`.
* **Legacy credentials:**
  * They are read, listed separately, never removed by `delete_owned`, and removed by an explicit `delete`.
  * Replacing a legacy key writes the new key only in the namespace.
* **Two installations, each with its own SQLite database and namespace, sharing one Credential Manager:**
  * The namespaces are distinct and stable.
  * A cleanup in A deletes only A's old unused credential. A's active key is protected, and B's active and
    unused credentials survive.
  * A second run deletes nothing.
  * Shared legacy credentials survive cleanup in both installations and are reported as `legacy_uncertain`.
  * A cancel request still prevents every deletion.
  * A malformed stored namespace fails closed and is never replaced.
  * The production runtime uses the database's namespace.
* **API level:** legacy credentials are reported as uncertain and never cleaned. A configured legacy key is
  `present` and `active_legacy`, survives cleanup, and an explicit replacement moves it into the namespace.
* **Opt-in Windows Credential Manager** (throwaway namespaces and values, on this machine): **2 passed**.
  Enumeration lists exactly the throwaway namespace's entries, a second namespace lists none of them, and its
  `delete_owned` cannot remove them.
* **Full `scripts/check.ps1`:** all checks passed. Backend 682 passed, 8 skipped. API contract current, with
  `schema.d.ts` regenerated for the report and result fields. Frontend type check and lint passed, and the
  frontend tests had 36 passed.

### Remaining limitations

* **Cloned data roots** (resolved by canonical installation ownership below). A copy of a whole data root
  (database included) had the same namespace and was treated as the same installation.
* **Deleted databases.** Credentials of a deleted database's namespace stay in Credential Manager and are
  invisible to every installation. They have to be removed manually.
* **Legacy ownership.** Legacy credentials that are not the configured key stay until the user removes them
  manually, because their ownership cannot be established.

## 8.5 — AI Provider Manager UI: model checks, credential inventory and cleanup

**Starting commit:** `2b0f57b7162a093c042031f4e57ff57e79b163c0` (namespace hardening). Destructive controls
were added only after the per-installation namespace was in place. No migration.

### Backend contract (one additive field)

`ModelOut.check_supported` (from `AIAdmin`'s metadata-checkable providers): `true` for Gemini models, `false`
for OpenRouter. With it, the UI does not hardcode provider IDs, and OpenRouter can never be offered a check.
`schema.d.ts` is regenerated. Test: `test_models_say_whether_availability_can_be_checked`.

### Frontend

* **Shared job widget** (`pages/ai/JobProgress.tsx`). This is the connection-test widget, generalized. It
  shows the job link and status badge, a cancel button while queued or running, "stopping…", the safe error
  text, and a final-outcome slot. It uses the existing `useJob` and `useCancelJob`; there is no new polling.
  The provider connection test now uses it unchanged.
* **Models tab** (`ModelsPage.tsx`). Each Gemini model has a "Check availability" button. Its accessible name
  includes the model, for example `Check availability: Gemini 3.8 Flash`.
  * It is disabled, with the reason shown, when the provider is disabled, there is no key, or the model is
    unregistered or disabled.
  * Clicking calls `POST /api/v1/ai/models/check`, follows the job, and refreshes all AI queries when the job
    finishes. The check never starts or repeats on its own; after it finishes the button becomes "Check
    again".
  * Outcomes:
    * Available: "metadata lists this model for text generation", with the explicit caveat that this key's
      generation access, quota and tier are not confirmed.
    * `not_found`: "reported this model as not found".
    * `no_text_generation`: "exists, but its metadata does not offer text generation".
    * Not recorded: "the API key changed during the check, so this result was not saved".
    * Failed: the job's safe error plus "Inconclusive: the model's availability was left unchanged".
    * Cancelled: "the availability shown is the last recorded result".
  * `last_validated_at` is shown as "Checked …".
  * OpenRouter models show "Cannot be verified yet…", have no check button, and stay "Availability unknown".
  * The copy saying model confirmation is "not supported yet" was replaced.
* **Stored credentials panel** (`CredentialsPanel.tsx`, on the Providers tab).
  * It reads `GET /api/v1/ai/credentials` only. Opening the page never posts anything, and there is a manual
    Refresh button.
  * Per provider it shows the configured key (stored, missing with "add the key again", or none), a note when
    the key is in the older shared format, and the counts: unused, too recent to clean, unknown write time,
    and oldest unused.
  * It also shows the counts of legacy credentials (owner uncertain, never cleaned up), credentials of unknown
    providers, and unrecognized entries, with a note that the studio never deletes them.
  * Loading, error (for example `503` when the store is unavailable) and empty states are handled.
  * It never renders a key, target name, reference or namespace; only counts and timestamps reach it.
* **Cleanup.** "Clean up N…" appears only when `unused_cleanable > 0`. Otherwise the panel says "Nothing to
  clean up" or "N kept for now".
  * The button opens `ConfirmDialog`, a new accessible modal: `role="dialog"`, `aria-modal`, labelled and
    described.
  * Focus starts on the safe choice ("Keep them"). Tab and Shift+Tab are trapped inside the dialog. Escape
    cancels. Focus returns to the button that opened it.
  * The dialog names the provider and count. It lists what is always kept: the configured key, recent and
    unknown-time credentials, legacy credentials, and other providers' and installations' credentials. It
    states that deletion cannot be undone.
  * Only "Delete unused credentials" sends `POST /api/v1/ai/credentials/cleanup` with `confirm: true`.
  * The job is shown with cancel support. The result reports removed, kept-recent, kept-unknown-time,
    kept-became-active, and failed with "run again". A cancelled or failed job is explained.
  * The inventory refreshes when the job finishes. While one cleanup runs, the other cleanup buttons are
    disabled.

### Files

* `backend/app/ai/admin.py`, `backend/app/api/ai.py`, `backend/tests/ai/test_model_check.py`
* `frontend/src/api/aiQueries.ts`, `frontend/src/api/client.ts`, `frontend/src/api/schema.d.ts`
* `frontend/src/pages/ai/JobProgress.tsx` (new), `ConfirmDialog.tsx` (new), `CredentialsPanel.tsx` (new),
  `ModelsPage.tsx`, `ProvidersPage.tsx`
* `frontend/src/styles.css`, `frontend/src/pages/ai/credentials.test.tsx` (new)

### Tests

`frontend/src/pages/ai/credentials.test.tsx` adds 15 tests.

* **Model checks:**
  * Start, follow, refresh, and the honest wording for an available model.
  * Both unavailable reasons, the not-saved warning, a failed (inconclusive) check, and cancellation.
  * OpenRouter shows no check and stays unknown.
  * A blocked check explains why, and a refused request is shown.
* **Credentials:**
  * Counts appear with no identifier in the DOM, and opening the page makes no write request.
  * No cleanup is offered when nothing is cleanable, and a legacy configured key is explained.
  * Empty and error states.
  * Dialog semantics: initial focus, Tab trap, Escape and "Keep them" send nothing, and focus returns.
  * A confirmed cleanup sends the right body, reports its counts including failures, and refreshes the
    inventory.
  * Cancellation, a failed job, and a refused request.

The existing 36 frontend tests pass unchanged.

**Full `scripts/check.ps1`:** all checks passed. Backend 683 passed, 8 skipped. API contract current.
Frontend type check and lint passed. Frontend tests: 51 passed in 5 files.

### Not verified

* The UI was exercised only through Vitest and jsdom. It was not opened in a browser against a running API
  and worker.
* Browser-level focus behaviour and the visual layout of the dialog are therefore untested.

### Remaining limitations

* "Check availability" exists only for Gemini. OpenRouter stays unverifiable until Batch 8.3 is unblocked.
* The 10-minute cleanup window is shown as a constant in the UI copy, matching `CLEANUP_MIN_AGE`. It is not
  read from the API.
* Release verification (Batch 8.6) is not done.

## 8.4 security remediation — canonical installation ownership

**Starting commit:** `f618d2ef3910fc642e37066606058a92a1ff9616`. No migration.

**Confirmed problem (Codex):** the credential namespace lives in the installation's SQLite database. A copied
data folder therefore carried the same `ai.credential_namespace` and addressed the same Credential Manager
entries. Key replacement, key removal and cleanup in one copy could break the other, and the legacy v1
fallback had no ownership check at all.

### Design

* **Ownership registry outside the data root** (`app/ai/ownership.py`):
  * Location: `HKEY_CURRENT_USER\Software\GTA6MediaStudio\CredentialOwnership`.
  * Value `<namespace>` (REG_SZ) holds `{"v": 1, "root": "<canonical data root>"}`. Value `legacy-v1` holds the
    same record for the one installation allowed to use legacy credentials.
  * Every record is a single `RegSetValueEx`, so writes are atomic.
  * Claims run under the named mutex `Local\GTA6MediaStudio.CredentialOwnership`, with a 15 s timeout that
    fails closed. An abandoned mutex is safe, because every claim re-checks under the lock. A per-process
    lock is held as well.
  * The registry holds no key or credential value.
* **Canonical data-root identity:** `canonical_root` uses the real path (`os.path.realpath`, strict) and folds
  case with `normcase`.
  * Junctions and symbolic links anywhere in the configured path are rejected (`check_configured_root`).
  * Other aliases (case, 8.3 names, `subst`) resolve to the same directory and are treated as the same
    installation. A copy is a different directory.
* **Resolution** (`CredentialOwnership.resolve`). It applies only claims that are always safe and never
  depend on which installation starts first:
  * **No namespace yet:** a new random namespace is claimed in the registry *before* it is stored in the
    database. A crash in between leaves only an unused registry value.
  * **Standard location** (`%LOCALAPPDATA%\GTA6MediaStudio`, from `app.config.default_data_root`): an
    unregistered namespace is claimed automatically. So is legacy v1 ownership when nobody holds it.
  * **Custom location with an unregistered namespace:** status `unconfirmed`, credentials locked.
  * **Namespace registered to another root:** status `foreign`, credentials locked. `original_present` says
    whether the owner's root still has a studio database.
  * **Damaged or unreadable records, a malformed stored namespace, an unusable path, or a lock timeout:**
    status `invalid`, fail closed, no automatic repair. A damaged legacy record only removes legacy access.
* **Enforcement:**
  * `create_ai_runtime(..., data_root=layout.root)` is now used by both the API and the worker. Its only
    store factory resolves ownership and builds `WindowsCredentialManagerSecretStore(namespace,
    legacy_access=…)`.
  * Unless the status is `owned`, the factory raises `CredentialOwnershipError`. That error is a
    `SecretStoreUnavailableError`, so every existing path fails closed: key save, replace and remove,
    provider test, model check, generation, inventory and cleanup.
  * `AIAdmin` maps the error to `409`, "AI credentials are locked …".
  * `POST /credentials/cleanup` checks ownership before queuing. The cleanup job fails with "AI credentials
    are locked: credential ownership is not resolved".
* **Legacy v1 enforced on every path:**
  * `get` falls back to v1 only with `legacy_access`. `delete` (key replacement and removal) removes the v1
    target only with `legacy_access`. Cleanup never touches v1 at all.
  * A store without legacy access cannot read, overwrite or delete a v1 credential, even when its database
    references that credential's ID.
  * The inventory counts a v1 credential as the configured key only for the legacy owner. Every other v1
    credential is `legacy_uncertain`.
* **Explicit actions.** Each needs `{"confirm": true}`, runs under the lock, re-checks the state there, and
  never deletes a credential:
  * `POST /api/v1/ai/credentials/ownership/confirm`: confirms an `unconfirmed` custom installation as the
    original.
    * It is refused when the standard installation's database (opened read-only) holds the same namespace,
      because the folder is then its copy. It is also refused when the standard database cannot be read.
    * It also claims legacy ownership, but only if nobody holds it and the standard location has no
      database.
    * It is offered to an owned custom installation as `legacy_claimable` under the same conditions.
  * `POST …/ownership/register-independent`: claims a new namespace, then stores it, clears every
    provider's `secret_ref` and test status, and resets model availability. The user re-enters the keys.
  * `POST …/ownership/transfer`: allowed only for `foreign` when the registered root no longer holds a studio
    database (a moved installation). The legacy record moves only if it pointed at the old root.
  * `GET …/ownership` returns the status, the flags and a fixed message. It never returns a namespace,
    registry path or folder path.
* **Backup, restore and relocation:**
  * A restore at the same canonical path keeps ownership.
  * A copy, or a restore into another folder, is `foreign` and must register independently.
  * A moved original needs an explicit transfer. A transfer is refused while the old location still has a
    database.
* **UI** (`OwnershipNotice.tsx`, `CredentialsPanel.tsx`):
  * A notice at the top of the Providers tab explains a locked state. It offers only the actions the backend
    allows, each behind the accessible `ConfirmDialog`.
  * The stored-credentials panel does not request the inventory and offers no cleanup unless ownership is
    `owned`, including when ownership cannot be checked.
  * An owned custom installation with claimable legacy keys gets a separate notice.
  * Model checks and availability wording are unchanged.

### How existing originals keep their keys

* **Standard installation:** its existing namespace and legacy record are claimed automatically on the
  first resolution. Its v2 and v1 keys keep working without being re-entered.
* **Custom-location original:** stays locked until the user confirms it. Then it keeps its namespace, its
  v2 keys and (when the standard location has no database) its v1 keys.

### Files

* **Backend:** `app/ai/ownership.py` (new), `app/ai/secrets.py`, `app/ai/credentials.py`, `app/ai/service.py`,
  `app/ai/gateway.py` (`reset_secret_store`), `app/ai/admin.py`, `app/api/ai.py`, `app/jobs/ai_jobs.py`,
  `app/main.py`, `app/worker.py`, `pyproject.toml` (a pytest marker).
* **Backend tests:** `tests/conftest.py` (autouse in-memory ownership registry, so the suite never touches
  HKCU), `tests/ai/fakes.py`, `tests/ai/test_credential_ownership.py` (new),
  `tests/ai/test_windows_ownership_integration.py` (new, opt-in), `test_credential_cleanup.py`,
  `test_secrets.py`, `test_gateway.py`, `test_gemini_adapter.py`.
* **Frontend:** `src/api/aiQueries.ts`, `src/api/client.ts`, `src/api/schema.d.ts`,
  `src/pages/ai/OwnershipNotice.tsx` (new), `CredentialsPanel.tsx`, `ProvidersPage.tsx`, `credentials.test.tsx`.

### Tests

`tests/ai/test_credential_ownership.py` has 23 tests:

1. Standard upgrade keeps the namespace, the v2 and v1 keys, and the registry records, with no key in the
   registry.
2. A copy started before the original stays `unconfirmed`. Its confirmation is refused as a copy of the
   standard installation, it is locked for set, remove, report and cleanup, and it becomes `foreign` once the
   original starts.
3. A copy started after the original is `foreign` and locked.
4. Six simultaneous resolutions of one installation agree on one namespace. Four simultaneous new
   installations get distinct namespaces.
5. Two databases share one fake Credential Manager.
6. to 8. A copy cannot replace, remove or clean up the original's credentials, and nothing changes on either
   side. After independent registration, replacement and removal in either installation never affect the
   other.
9. A copied pre-namespace database cannot read, overwrite or delete the v1 key. The standard original keeps
   it.
10. A custom original is locked until confirmed and then keeps its namespace and keys. A second copy of it is
    `foreign` and cannot confirm. A custom installation cannot take legacy ownership from the standard one.
11. Transfer is refused while the old location exists and allowed after a move. A backup restored in place
    keeps ownership; restored elsewhere it is `foreign`.
12. A failed registry claim stores no namespace and the next attempt succeeds. A lock failure fails closed. An
    independent registration interrupted after the claim changes nothing and can be retried.
13. Damaged records fail closed and are never repaired. A damaged legacy record removes legacy access only.
    Unresolved ownership blocks the inventory (`409`), cleanup (`409`) and key saves (`409`). The cleanup job
    fails without deleting. Ownership actions need `confirm: true`. The ownership response contains no
    namespace, registry path or folder path.
14. All existing provider, model-check, cleanup and secrets tests pass. `test_secrets.py` adds: without legacy
    access, a store never reads, deletes or replaces a v1 credential.

**Frontend** (`credentials.test.tsx`, 5 new tests):

* A locked panel does not request the inventory, offers no cleanup, and shows no identifier.
* Independent registration happens only after confirmation; Escape sends nothing.
* Confirmation and transfer are offered only when the backend allows them, and refusals are shown.
* An owned custom installation with legacy keys gets its own notice.
* An ownership check that fails keeps the panel locked.

**Opt-in Windows integration** (`STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1`, run on this machine with a
temporary HKCU key, a temporary mutex and throwaway credentials): **5 passed**, 3 ownership and 2 Credential
Manager.

* The real registry reads and writes records and rejects non-REG_SZ values.
* The real mutex serializes five simultaneous registrations into one namespace.
* A real copied data folder is `foreign` and locked. After independent registration it stores its key in its
  own namespace, while the original's key is unchanged.
* No temporary registry key was left behind, and the production key was not created.

**Full `scripts/check.ps1`:** all checks passed. Backend 707 passed, 11 skipped (the opt-in Windows tests, now including the 3 ownership tests, and one symlink test that needs privileges). API contract current. Frontend type check and lint passed. Frontend tests: 56 passed in 5 files.

### Remaining limitations

* **Wiped registry.** If HKCU is wiped (another Windows profile, a reset), the standard location re-claims
  automatically and a custom location needs confirmation again.
* **Something placed at the standard path.** A copy put at the standard path while the original is elsewhere
  and unregistered would be treated as the standard installation.
* **Mutex scope** (fixed by the P1 remediation below). The mutex was per logon session (`Local\`).
* **Old namespaces.** Credentials of a namespace whose database is gone stay in Credential Manager, invisible
  to every installation. Remove them manually.
* **Registry cleanup.** No action deletes registry records. Unused records are harmless and contain no
  secrets.
* **Browser.** The UI was verified with Vitest and jsdom only, not in a browser against a running API.

## 8.4 P1 remediation — cross-session ownership lock

**Starting commit:** `5be1dc1dcdc9d6133da3d584cd7f35fed109b4ab`. No migration.

**Confirmed problem (Codex P1):** the ownership mutex `Local\GTA6MediaStudio.CredentialOwnership` lived in the
session namespace. Two logon sessions of the same Windows user could therefore run the registry
read → check → write sequence at the same time, and two installations could both believe they owned one
namespace.

### Microsoft documentation checked

* **Kernel Object Namespaces.** Each session has its own namespace, and the `Global\` prefix selects the
  global namespace shared by all sessions. Creating a *file-mapping or symbolic-link* object in `Global\` from
  a session other than 0 needs `SeCreateGlobalPrivilege`; mutexes are not in that list. Confirmed in
  practice: a standard user process on this machine created the global mutex.
* **CreateMutexW.** When the named mutex already exists, its security descriptor is ignored and the existing
  object is opened. The documentation warns that another user can create the mutex first.
* **WaitForSingleObject.** `WAIT_ABANDONED` grants ownership to the caller, and "you should check [the
  protected state] for consistency". `WAIT_TIMEOUT` and `WAIT_FAILED` are failures.

### Implementation (`app/ai/ownership.py`)

* **Name:** `user_mutex_name(sid)` gives `Global\GTA6MediaStudio.CredentialOwnership.<first 32 hex of
  SHA-256(user SID)>`. Every session of one user gets the same name; different users get different names.
  The raw SID never appears in the name, logs or UI. Opt-in tests add a suffix so they never contend with
  the production lock.
* **Security descriptor:** `mutex_sddl(sid)` is `O:<user SID>D:P(A;;GA;;;<user SID>)(A;;GA;;;SY)`.
  * The owner is the user, and the DACL is protected (no inheritance).
  * Full access is granted only to that user and LocalSystem.
  * The handle is not inheritable.
* **`GlobalUserMutex.held()`:**
  1. `CreateMutex` with that descriptor. Any error, including `ERROR_ACCESS_DENIED`, raises
     `OwnershipRegistryError`.
  2. The owner of the opened object is read back with `GetSecurityInfo(SE_KERNEL_OBJECT,
     OWNER_SECURITY_INFORMATION)` and must be the current user. A mutex squatted by another account is
     never waited on and never trusted.
  3. `WaitForSingleObject` with a 15 s timeout. Timeout, failure or an exception means fail closed.
     `WAIT_ABANDONED` is accepted, because every claim re-validates the state under the lock.
  4. `ReleaseMutex` runs whenever the mutex was acquired, including when the protected section raises.
     `CloseHandle` always runs.
* **`WindowsOwnershipRegistry`** reads the user SID from the process token (`app.storage.acl.current_user_sid`)
  and uses that mutex for `lock()`.
* **Verified claims:** every ownership write now goes through `_claim`, which writes the record, reads it
  back and requires the expected owner (`OwnershipRegistryError` otherwise), while the lock is held. No
  registry write exists outside a locked section.

### Ownership mutations protected

Each runs in one locked section: acquire → read → validate → write → verify → release.

* **`CredentialOwnership.resolve()`:**
  * Claiming a new namespace.
  * The standard-location claim of an unregistered namespace.
  * The standard-location legacy v1 claim.
* **`confirm_original()`:** custom-installation confirmation and the explicit legacy claim.
* **`register_independent()`:** independent registration, and recovery or re-registration from `foreign`,
  `unconfirmed` or `invalid`.
* **`transfer()`:** relocation, including moving the legacy record.

`resolve()` and every action first re-resolve the state under the lock, so a decision is never based on
state read outside it.

### Evidence

* **Unit tests** (`tests/ai/test_ownership_lock.py`, 19 tests):
  * Naming is `Global\` and never `Local\`, has no raw SID, is equal for one user and different for two.
  * The exact restrictive SDDL is used.
  * The normal path waits, releases and closes. An abandoned mutex is acquired and released.
  * A timeout or `WAIT_FAILED` never runs the protected section and releases nothing. Access denied on
    creation fails closed. A wait error closes the handle.
  * A squatted mutex is never waited on. The mutex is released when the protected section raises.
  * **Race:** four data folders confirming one namespace at the same time end with exactly one owner and
    three `foreign`. The negative control without the lock produces more than one claim.
  * The loser of a race cannot get a credential store, while the winner's credential is intact.
  * A lock failure blocks every mutation path and writes nothing. A claim that does not read back fails
    closed.
* **Opt-in Windows** (`STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1`, run twice on this machine): **7 passed,
  1 skipped**.
  * Separate processes in session 3: a process holding the real global mutex blocks another process's
    acquisition (it waited at least 1.5 s and timed out), and the lock is free after release.
  * Two processes confirming two copies of one namespace at the same instant, with the real registry and
    mutex, end with exactly one `owned` and one `refused`. A final resolution gives one `owned` and one
    `foreign`. Both ran in session 3, PIDs recorded.
  * The earlier HKCU and Credential Manager tests also pass, and no temporary registry key remains.
  * **Skipped:** `test_cross_session_evidence_from_the_manual_harness`.
* **Cross-session verification is NOT done.** This environment cannot open a second logon session for the
  same user without that user's credentials (Remote Desktop or fast user switching). The manual harness
  `tests/manual/cross_session_ownership_harness.py` (`hold`, `probe`, `summarize`) records each process's
  Windows session ID. Its docstring has exact instructions. Its output can be validated with
  `STUDIO_CROSS_SESSION_EVIDENCE=<folder>`, and the test fails unless the two session IDs differ.

**Full `scripts/check.ps1`:** all checks passed. Backend 726 passed, 14 skipped (the opt-in Windows tests and
one symlink test that needs privileges). API contract current. Frontend type check, lint and 56 tests passed.

### Files

* `backend/app/ai/ownership.py`
* `backend/tests/ai/test_ownership_lock.py` (new)
* `backend/tests/ai/test_windows_ownership_integration.py`
* `backend/tests/manual/cross_session_ownership_harness.py` (new)
* This report

### Remaining limitations

* **Cross-session.** Verification across two real logon sessions is pending the manual run.
* **Squatting causes denial of service only.** Another local account that creates the mutex name first
  cannot break ownership, because its object is rejected. It can, however, keep this user's ownership
  changes failing, a risk the CreateMutex documentation also notes.
* **No cross-session synchronization below session level.** An elevated administrator or a service running
  as a different account is a different user and uses a different lock. HKCU is per user anyway.
* **Lock timeout.** The 15 s timeout means a very slow holder makes the other side fail closed; it never
  makes it proceed.

### Harness correction (Codex audit of `aacf7f5`)

**Finding:** the manual probe treated any `OwnershipRegistryError` as successful blocking. An access-denied,
creation or ownership failure could therefore produce a false PASS.

**Change** (`backend/tests/manual/cross_session_ownership_harness.py`, test tooling only; the production
ownership code is unchanged):

* **Classified attempts.** Each attempt is classified as `acquired`, `abandoned`, `timeout`, `wait_failed`,
  `access_denied`, `create_error`, `owner_mismatch` or `wait_error`.
  * The measured wait and any Win32 error are recorded.
  * Every acquired mutex is released and every handle closed.
  * Only the dedicated `.cross-session-check` suffix is accepted, never the production name.
* **Local control.** `hold` acquires the Global test mutex and a Local mutex with the same tail. `probe` must
  get the Global `timeout` and then acquire the identically named Local mutex immediately. In another
  session that Local name is a different object.
* **Strict evaluation.** `evaluate` (used by `summarize` and by the evidence test) returns PASS only if all of
  these hold:
  * The two session IDs differ.
  * The user-identity hashes are equal; the raw SID is never written.
  * The Global test mutex name is identical in both runs.
  * The Global probe timed out after 90–100 % of the configured timeout, plus at most 3 s.
  * The probe used the same timeout as the evaluation.
  * The Local control was acquired within 1 s.
  * The probe window lies inside the hold window, with a clean release reported by the same PID.
  * No Win32 error occurred.

  Missing files or measurements give INCONCLUSIVE; contradicting evidence gives FAIL. Exit codes: 0 PASS,
  1 FAIL, 2 INCONCLUSIVE.

**Tests:**

* `tests/ai/test_cross_session_harness.py` (41 tests):
  * Access denied, `WAIT_FAILED`, creation errors, owner mismatch, immediate acquisition, an abandoned mutex,
    a too-short or too-long wait, Win32 errors, a Local control that is not acquired or is slow, same-session
    evidence, a different user, different names, the production name, a probe outside the hold window, an
    unclean or missing hold release, and missing files or measurements: none of them passes.
  * Complete evidence passes.
  * Acquired mutexes are released even when the holder is interrupted.
* The opt-in same-session process test now asserts a real Global `timeout`, and that `evaluate` returns FAIL
  ("same logon session").
* A real end-to-end dry run in one session (session 4) produced FAIL with exit code 1, for "same logon
  session" and "Local control was not acquired".

Cross-session verification is still pending the manual run in two real logon sessions (instructions in the
harness docstring).

## 8.6 — Release hardening

**Starting commit:** `880253d446dd845990646985c34447375aa70728`. No migration. **M2 is not released.** See
`M2_RELEASE_CHECKLIST.md`: gate G1 (two-session evidence for the ownership lock) and gate G2 (independent
audit) are open.

### Safe release option

* `Settings.enable_credential_cleanup` (`STUDIO_ENABLE_CREDENTIAL_CLEANUP`) defaults to `false`.
* When it is false:
  * `ai.credential_cleanup` is not registered, so the worker cannot run it.
  * `POST /api/v1/ai/credentials/cleanup` answers `409 credential cleanup is disabled in this release`.
  * `CredentialReportOut.cleanup_enabled` tells the UI, which shows "Cleanup is disabled in this release"
    and offers no control.
* Ownership protections and every non-destructive AI function are unchanged.
* The cleanup test modules enable the flag explicitly.

### Verification added

* **`backend/tests/test_m2_release.py`** (8 tests):
  * Cleanup is disabled by default and can be enabled.
  * An M1-era (0002) database upgrades to head through `db upgrade`, with a verified backup, its data kept,
    exact model parity, and an ownership namespace created afterwards.
  * head → 0002 → head keeps M1 data and the namespace row.
  * **End-to-end mocked workflow** in the real JobRunner, with production-shaped ownership and a fake
    Credential Manager: provider test, model check, default model, then a generation through the gateway.
    It produces 3 ledger rows with NULL usage and cost where unknown, and the usage summary keeps unknown
    costs out of the totals.
  * **Leak scans** of all API responses, OpenAPI, log records, log files, the SQLite file and WAL/SHM, and a
    verified backup, in UTF-8 and UTF-16LE. They look for the key, prompt and answer canaries, the
    credential target prefix and the namespace (the namespace is checked outside SQLite, where it is
    stored by design).
  * **API contract:** every `/api/v1/ai` operation in OpenAPI (18) requires the token and a loopback
    Host/Origin. AI validation errors omit input and are `no-store`. No generation route exists, and no
    output schema has a secret field.
* **`frontend/src/test/noBrowserStorage.test.ts`:** application sources use no `localStorage`,
  `sessionStorage`, `indexedDB`, cookies or console output.
* **Frontend:** a test for the disabled-cleanup panel.
* **Opt-in Windows** (re-run): Credential Manager 2 passed; ownership registry and global mutex 5 passed;
  1 skipped (the G1 evidence test).
* **Production build:** `npm run build` succeeded, and the bundle contains none of the scanned patterns.

### Documentation

* `docs/ARCHITECTURE.md`: new §5 on the AI gateway and credentials. The milestone status says M2 is
  implemented with its release blocked. The deferred list is now §7, and `AGENTS.md` and ADR-001 references
  are updated to match.
* `README.md`: M2 status and the cleanup setting.
* `docs/DECISIONS.md`: ADR-004 (per-installation credential ownership).
* The spec and plan status lines are updated.
* `M2_RELEASE_CHECKLIST.md` is new.

### Remaining release blockers

* **G1:** no evidence from two real logon sessions. The harness and instructions are ready.
* **G2:** independent audit of the work from `5be1dc1` onward.
* **Browser check:** the UI has not been opened in a real browser against a running API and worker. This is
  recommended before release.
* **Accepted limitations** for the release notes: OpenRouter is not verifiable (8.3), and costs are unknown
  without configured prices.

### Harness P2 fixes (Codex audit of `a4487c4`)

Test tooling only. Production ownership code and the Batch 8.6 implementation are unchanged.

* **`confirm` never touches the production lock.** `validate_confirm_target` runs before any registry or
  mutex object is constructed. It requires exactly the per-test suffix the multi-process tests use
  (`.test-` + 32 lowercase hex) and exactly a temporary key
  (`Software\GTA6MediaStudio-test-<32 hex>\CredentialOwnership`). Empty, missing, production and any other
  suffixes or keys exit with an error.
* **Strict evidence.** `evaluate` returns FAIL for malformed evidence before any other check:
  * wrong `mode` values (`hold`, `hold_end`, `probe`);
  * user identity hashes that are not strings matching `[0-9a-f]{32}`;
  * session IDs that are not non-negative integers (booleans excluded);
  * missing or non-dictionary Global/Local records;
  * PIDs that are not positive integers (booleans excluded).
* **Tests** (`tests/ai/test_cross_session_harness.py`, 83 in total):
  * Ten bad suffixes (empty, missing, the manual suffix, malformed forms) and eight bad keys (including the
    production key) are refused, with a guard proving no registry or mutex was constructed. The CLI path
    with `--suffix ""` is refused the same way.
  * Integer, boolean, uppercase and short identities; boolean, negative and string session IDs; wrong
    modes; malformed nested records; invalid PIDs; and equal-but-invalid identities all FAIL.
  * Session 0 is valid, and complete evidence still passes.
* The opt-in two-process race test still passes with the validated test key and suffix.

### Ownership mutex DACL read-back (Codex final M2 audit, P2)

**Finding:** the application verified only the owner SID of an existing Global ownership mutex. A same-user
process could pre-create it with a broader DACL and it would still be accepted.

**Verified first.** A real mutex created by this application with `mutex_sddl()` reads back as:

* control `0x9004`: self-relative, DACL protected, DACL present;
* exactly two `ACCESS_ALLOWED` ACEs, each with ACE flags `0` and mask `0x001F0001`. `GA` maps to
  `MUTEX_ALL_ACCESS`, which is `STANDARD_RIGHTS_REQUIRED | SYNCHRONIZE | MUTANT_QUERY_STATE`;
* trustees: the user and `S-1-5-18`.

**Change** (`GlobalUserMutex.descriptor_problem`, `app/ai/ownership.py`):

* Every opened handle, newly created or pre-existing, is read back with `GetSecurityInfo(SE_KERNEL_OBJECT,
  OWNER | DACL)`. It must match the policy above exactly:
  * the owner is the user;
  * the DACL is present, not NULL and protected;
  * there are exactly two allow ACEs, with no ACE flags (nothing inherited or inheritable), exactly
    `MUTEX_ALL_ACCESS`, and the user and SYSTEM as trustees, in any order.
* Anything else is rejected: unexpected ACEs or trustees, deny or other ACE types, broader or narrower masks,
  inherited ACEs, missing ACEs, an absent, NULL or unprotected DACL, a different owner, or a descriptor that
  cannot be read or parsed.
* A rejection raises `OwnershipRegistryError` before the mutex is waited on, so every ownership change fails
  closed. The object is never repaired or replaced. A warning without any SID is logged.
* pywin32 owns and frees the descriptor memory, and the handle is always closed.
* Naming, the namespace, the registry, the cleanup policy and the other code are unchanged.

**Tests:**

* **Unit** (`tests/ai/test_ownership_lock.py`, 21 new):
  * The expected descriptor is accepted, the owner and DACL are both read back, and trustee order doesn't
    matter.
  * Each of these is rejected before any wait, never repaired, with no SID in the log: a broader DACL
    (an extra Everyone ACE), a wrong or duplicate trustee, a broader or narrower mask, deny ACEs, inherited
    and inheritable ACEs, missing ACEs, an absent, NULL or unprotected DACL, an owner mismatch, an
    inspection or SID-conversion failure, and a malformed ACE.
* **Opt-in Windows** (real mutexes, test-only `.test-<hex>` names, run on this machine): **14 passed,
  1 skipped**, which is the G1 evidence test.
  * A mutex created by the application passes the read-back.
  * Same-user pre-created mutexes are rejected:
    * with Everyone added;
    * with Authenticated Users instead of SYSTEM;
    * with narrower SYSTEM access;
    * with an unprotected DACL;
    * with SYSTEM missing;
    * with a NULL DACL.
  * After a bad object is gone, the application creates a correct mutex.

**Limitation:** G1 (two-session evidence) is still open. This change does not verify cross-session behaviour.

## Release strategy change — conditional internal use (documentation only)

Decided by the architect against audited HEAD `2cd339285d2a6c44c04c15102619a4f91ae37f61`. No production
code, security implementation, tests, harness or configuration defaults changed.

* **G2 closed.** The independent Codex final M2 audit and the focused review of the DACL read-back
  remediation passed with findings; the original DACL P2 is resolved. The follow-up audit report is not
  checked into this repository.
* **G1 open / not verified.** A Task Scheduler S4U experiment is invalid for G1: the probe ran in
  Session 0 and the Local mutex control also timed out. Cross-session serialization is not empirically
  proven, and no G1 result is claimed.
* **Conditional internal use permitted:** one interactive Windows session, one installation, one data
  root, default configuration. Multiple simultaneous application copies and ownership operations across
  Windows sessions are prohibited until G1 is verified.
* **Cleanup stays disabled** (`STUDIO_ENABLE_CREDENTIAL_CLEANUP=false` by default).
* **Full M2 release remains blocked by G1**; M2 is not merged to `main`.
* **M3** may proceed on a separate branch and must not silently depend on unverified cross-session
  ownership behaviour.

Details: `docs/roadmap/M2_RELEASE_CHECKLIST.md`.
