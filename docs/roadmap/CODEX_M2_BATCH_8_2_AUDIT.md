# Independent Audit — M2 Batch 8.2

**Audited branch:** `feature/m2-ai-provider-gateway`  
**Audited HEAD:** `29effbe7e5b5fdbb8804ae9e0df45377d679d0af`  
**Audit date:** 2026-11-21  
**Scope:** Batch 8.2 implementation and focused tests; no live provider requests.

## Overall verdict: PASS WITH FINDINGS

Batch 8.2 is well-contained: Gemini model checks use a fixed read-only metadata `GET`, inspect `supportedGenerationMethods`, write one NULL-usage/NULL-cost ledger attempt, and have transactional cancellation/key-reference checks before availability is persisted. API key handling and adapter errors remain secret-safe. The core uncertainty is semantic: metadata compatibility is not the same as proven `generateContent` access, and blanket HTTP 404 handling can persist a false “unavailable” state.

**Recommendation:** accept the implementation only if the product/UI meaning of `available` is explicitly limited to “metadata reports this model and advertises generateContent.” If `available` is intended to mean “generation is confirmed for this account,” Batch 8.2 should not be accepted with that claim. Before production use, narrow the 404 classification or preserve an inconclusive state for ambiguous 404s and communicate that metadata checks do not verify inference entitlement.

## Findings

### Critical

None found in the reviewed scope.

### High

None found in the reviewed scope.

### Medium

#### M1 — Metadata `available` can overstate actual generation eligibility

**References:** `backend/app/ai/adapters/gemini.py:144-169`; `backend/app/ai/manager.py:55-69`, `150-157`; `backend/app/ai/admin.py:434-443` (default usability calculation).

`check_model()` marks the model available when `models.get` returns the expected name and lists `generateContent`. That proves the metadata endpoint exposed a compatible model record, but it does not prove this project can actually invoke generation. Google's troubleshooting documentation explicitly says read-only model metadata (`models.list`) validates the key exists but does not check project tier eligibility or billing, and a 200 metadata response does not guarantee inference endpoints are enabled. Official Google support has also described `models.get` succeeding while `generateContent` returns 404 in project/model access cases.

Because model availability gates generation in the manager, the `available` state currently communicates more than the check can substantiate. Generation still fails safely at the provider boundary, but the user may rely on an optimistic state and encounter a later failure (possibly on a paid route).

**Minimal recommendation:** name/document this state as metadata-confirmed rather than generation-confirmed, and make the UI clarify that the check only verifies metadata capability. Do not add a generation probe without explicit user consent and charge disclosure.

#### M2 — Every metadata HTTP 404 becomes a successful “unavailable” result

**References:** `backend/app/ai/adapters/gemini.py:144-160`, `258-264`; `backend/app/jobs/ai_jobs.py:225-248`; tests `backend/tests/ai/test_model_check.py:134-137`, `219-227`.

`_handle(..., not_found_is_answer=True)` returns any HTTP 404 without reading/parsing its body. `check_model()` then returns `available=False`; the job marks itself succeeded and writes `availability="unavailable"`. The check does not distinguish an actual model-not-found response from a not-found API route/version/configuration error. The official model API defines `models.get` as a metadata lookup; Google’s troubleshooting guide separately warns to verify the API version, and the documented model resource distinguishes `name` and `baseModelId`. Thus HTTP status alone is not a reliable diagnosis of why this model lookup failed.

The check is scoped to the current configured key, and key replacement/removal resets the result, which limits persistence. Still, an endpoint/configuration incident can be stored as a definitive negative result instead of an inconclusive failure.

**Minimal recommendation:** inspect only allowlisted structured error codes from the 404 body and treat only an explicit model-not-found response as unavailable; map generic/resource/path 404s to a safe inconclusive provider error. Keep raw body text out of logs and responses.

### Low

#### L1 — Returned metadata name validation accepts any hyphenated suffix

**Reference:** `backend/app/ai/adapters/gemini.py:163-169`.

The returned `name` is accepted if it equals `models/{requested_code}` or merely starts with `models/{requested_code}-`. Google’s model resource documents a versioned name and a separate `baseModelId`. The prefix check is intended to permit version IDs (and is covered for `-001`), but it would also accept a malformed/unexpected suffix such as `models/gemini-3.8-flash-not-the-requested-model`. This is low risk because the request is sent to a fixed Google HTTPS host and the endpoint path names the requested model, but validating `baseModelId` when present would make identity checking exact.

#### L2 — Cancellation can leave a successful metadata ledger attempt on a cancelled job

**References:** `backend/app/jobs/ai_jobs.py:232-248`; `backend/app/ai/gateway.py:324-341`.

The gateway finalizes the ledger as succeeded once the metadata response is received. If cancellation arrives after that response/ledger finalization but before availability persistence or job return, the job can finish cancelled while the outbound metadata attempt remains succeeded. This is consistent if the ledger describes the actual HTTP attempt and the job state describes user cancellation; it is worth keeping this distinction explicit in UI/reporting. Existing tests cover cancellation in-flight and cancellation before the database write, but do not assert the ledger/job outcome pair for cancellation in this post-response window.

## Verified implementation behavior

### Gemini endpoint, identity and capability detection

- Metadata lookup is `GET https://generativelanguage.googleapis.com/v1beta/models/{curated_provider_model_id}` with no body and the API key in `x-goog-api-key`; redirects are disabled, `trust_env=False`, TLS verification is on, and the response is size-limited. See `backend/app/ai/adapters/gemini.py:144-157`, `211-220`, `237-271`.
- The adapter accepts only the Gemini provider and a regex-constrained model code from the curated model info (`:181-185`). The route is not user-configurable.
- A 2xx response must be a JSON object with a matching model name and a list of string `supportedGenerationMethods`; only presence of the exact `generateContent` method yields `available=True` (`:161-169`). Missing/wrongly typed/malformed data, redirects, oversized bodies and transport failures are inconclusive errors.
- Status handling keeps 401 as authentication, 403 as permission, 429 as rate limited, 503 as retryable unavailable, 504 as timeout, and other 5xx as non-retryable unavailable. HTTP 404 is special-cased before that status mapping only for metadata lookup (`:258-309`).
- The adapter performs no generation request in this check and does not make hidden retries. The job type is non-user-startable through generic job creation, has one attempt and `RetryPolicy.FAIL` (`backend/app/jobs/catalog.py:31-36`).

### Availability state, key changes and cancellation

- The worker records a check result only when the current provider key reference still matches the one captured for the job and the job has not had cancellation requested, all under a write transaction (`backend/app/jobs/ai_jobs.py:172-202`).
- Key replacement resets availability and `last_validated_at` in the same activation transaction (`backend/app/ai/admin.py:291-315`); key removal clears test status and resets model availability (`:365-391`).
- A race where an API key changes while the check is in flight does not attach the old result to the new key (`backend/app/jobs/ai_jobs.py:233-242`; test `backend/tests/ai/test_model_check.py:338-352`).
- Cancellation is checked before result persistence and again transactionally against `cancel_requested`. A cancellation already committed before that transaction prevents availability mutation (`backend/app/jobs/ai_jobs.py:232-248`). The unavoidable boundary after a committed result is explicitly logged as “recorded before cancellation.”

### Ledger, usage and cost

- `model_check` creates one started attempt before the adapter network request; it records the actual model ID, provider, job and purpose. No model usage or pricing is fabricated: usage/cost sources are unavailable and amounts/currency remain NULL (`backend/app/ai/ledger.py:114-137`, `backend/app/ai/gateway.py:295-355`).
- The job uses a stable per-job-attempt idempotency key (`backend/app/jobs/ai_jobs.py:216-221`). The check’s read-only metadata operation does not represent model token consumption, so NULL is appropriate. A successful HTTP attempt can still be ledgered as success even if the later user-facing job is cancelled (L2).

### API and secret handling

- The queued payload contains only `model_id` and defaulted timeout, with strict validation and no credential field (`backend/app/jobs/ai_jobs.py:148-161`; `backend/app/api/ai.py:248-258`). The API route applies existing Studio-token middleware and only allows enabled, keyed, registered, enabled models whose adapter supports metadata checks (`backend/app/api/ai.py:248-258`, `backend/app/ai/admin.py:255-271`).
- API keys remain in the approved SecretStore; no key is put in request URL, model-check payload, result, or ledger. Adapter exceptions are normalized, no provider response text is surfaced, and tests assert the key and raw-body canary are absent (`backend/app/ai/adapters/gemini.py:21-27`, `:227-256`; tests `backend/tests/ai/test_model_check.py:120-126`, `165-170`, `181-202`).
- The metadata response is not treated as a provider connectivity test and does not alter `last_test_status` (`backend/tests/ai/test_model_check.py:199-201`).

## Two requested uncertainties

### Is the metadata request definitely non-billable?

**Verified:** the implementation sends a read-only HTTP GET to the official Gemini Models API resource, which Google documents as returning model version, token limits, supported functionality and other metadata. It does not call `generateContent`, send prompt content, or produce model token usage. The ledger therefore records NULL usage/cost.

**Not verified:** the official documentation reviewed does not make an explicit billing statement for `models.get` itself or guarantee it has no separate request quota. It is reasonable to infer that it incurs no generation-token charge, but that should not be presented as a documented billing guarantee. No live request was made.

### Does HTTP 404 reliably prove the model is unavailable?

**No.** A 404 means the requested resource was not found in the request context; it does not reliably prove global model unavailability or future generation eligibility. It can indicate a wrong model/resource path or API version; model access can also be project-specific. The official docs distinguish `not_found` from `model_not_found` in their generic API error reference, and troubleshooting warns that metadata success does not prove inference access. Official support/community reports describe metadata success alongside generation 404. Because this code discards the response body for all 404s, it cannot distinguish these cases. Its most defensible meaning is “this model lookup did not succeed for this key/API context,” not a definitive statement that the model is unsupported.

## Regression tests and quality

- Focused command run: `uv run --frozen --extra dev pytest tests/ai/test_model_check.py -q -p no:cacheprovider`
- Result: **36 passed**, one Starlette/AnyIO deprecation warning, 5.00 seconds.
- Tests use `httpx.MockTransport` and app test fixtures; the focused file made **no real network/provider calls**. No real credentials or paid calls were used.
- Good coverage: correct GET URL/header/no body; exact capability list; version suffix; unrelated name/method rejection; malformed/oversized/redirect responses; 401/403/429/500/timeouts/connect errors; availability transition; key replacement/removal reset; cancellation in-flight and before-write; no key/body leakage; no real provider call for unsupported adapters; one-attempt job policy; NULL ledger usage/cost.
- Gaps: no 404 body variants (model-not-found vs generic `not_found`/API path error); no assertion that a model marked available can still receive an inference-permission error; no post-response/pre-availability cancellation ledger assertion; no `baseModelId` mismatch test; no explicit error response for 404 path/configuration failure. The current all-404 fixture only tests `available=False`.
- No full suite was run, as this was a focused audit.

## Privacy / metadata billing assessment

No prompt, content or footage is transmitted during a model check. The credential is transmitted only in the header to Google's fixed API host over verified TLS. Metadata lookup is materially safer than a generation probe, but Google’s current docs do not explicitly promise zero request charges or no separate metadata quota; ledger values correctly remain unknown/NULL rather than zero. A successful check must not be described as proof of project billing eligibility or generation success.

## Research document and workspace integrity

- `docs/research/AI_PROVIDER_INTELLIGENCE_MATRIX.md` exists. It remained untracked and was not modified during this audit; its observed SHA-256 is `283597E63256CB9D07A08CA28DC5B6F91CFCA752843B27790F1DBD5FE7E17592`.
- The three pre-existing patch files were present and their hashes matched the prior recorded hashes:
  - `chapter-specific-doc.patch`: `4B0AA41E95C95B07D9DC7B50D7F23BB3E130EDBF78BDF5D87CD36B5B4CB4F27`
  - `db02-followup.patch`: `3CBC764D100A8DA1E3E1F86AAFFD19C761CE1B55E7003793126FCFC2879025B4`
  - `db02-reconciliation.patch`: `45CEC54A1CF63B22DF244E3CB1D1D965EA844EF35ECACC1A7BD7AD6B091702F3`
- No source files, existing project reports, branch refs or commits were changed. This audit report is a new untracked documentation file and was not committed.

## Official references checked 2026-11-21

- Google [Models API reference](https://ai.google.dev/api/rest/v1beta/models): `models.get` is `GET /v1beta/models/{model}` and returns model metadata; `supportedGenerationMethods` lists method names including `generateContent`; model resources define a versioned `name` and a distinct `baseModelId`.
- Google [Gemini troubleshooting](https://ai.google.dev/gemini-api/docs/troubleshooting): read-only `models.list` validates key existence but does not check project tier/billing; metadata 200 does not guarantee inference enabled; verify API version/model.
- Google [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing): generation pricing is token-based; no explicit `models.get` charge guarantee was found in reviewed pricing material.
- Google [API errors](https://ai.google.dev/gemini-api/docs/api-errors): generic error reference distinguishes resource `not_found` and `model_not_found`. This page is currently framed around the Interactions API; it is supporting context, not definitive documentation of every Gemini Developer API models.get error payload.
- Google support discussion documenting `models.get` success but `generateContent` 404: [Gemini 2.5 Flash metadata/generation mismatch](https://discuss.ai.google.dev/t/gemini-2-5-flash-models-get-returns-200-but-generatecontent-returns-404-not-found/195898). This is secondary evidence and should not be generalized as official contract behavior.

---

No live Gemini or other provider calls were made for this audit.
