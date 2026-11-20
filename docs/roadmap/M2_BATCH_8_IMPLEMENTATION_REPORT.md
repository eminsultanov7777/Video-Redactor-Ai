# M2 Batch 8 — Implementation Report

Batch 8 is implemented in sub-batches (see `M2_BATCH_8_IMPLEMENTATION_PLAN.md`). This report gains one
section per sub-batch. **M2 is not released:** 8.3–8.6 are still open.

| Sub-batch | Status | Commit |
|---|---|---|
| 8.1 Provider-test cancellation race | Done | `3b932607e3fee63e54e0a0b28683108c68bc27a9` |
| 8.2 Gemini model availability check | Done | the commit that adds this section (SHA given in the delivery message) |
| 8.3 OpenRouter availability | Not started | — |
| 8.4 Credential cleanup | Not started | — |
| 8.5 Frontend | Not started | — |
| 8.6 Release gate | Not started | — |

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
