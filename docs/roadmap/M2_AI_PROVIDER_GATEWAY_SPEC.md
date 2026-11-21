# M2 — AI Provider Gateway: Implementation Specification

**Status:** Implemented (Batches 1–8, except the evidence-gated 8.3) on `feature/m2-ai-provider-gateway`; release pending the gates in `M2_RELEASE_CHECKLIST.md`. The text below is the original plan.
**Baseline inspected:** `main` at `48d503a0c1c63ccdcc40ad2eb3ecdba047e32ec9`
**Scope:** Local provider configuration, secret storage, model selection, gateway contracts and usage/cost ledger. No M2 runtime implementation is included in this document change.

### Approved product decisions

- Ship the direct Google Gemini adapter first. Implement OpenRouter only after Gemini passes its provider-adapter contract tests.
- On Windows, evaluate `pywin32` / `win32cred` first for Windows Credential Manager. Select and verify one approved Windows backend explicitly; do not use automatic keyring backend selection or plaintext fallback.
- The initial M2 release records provider-reported token counts only. It does not estimate token counts unless a maintained, model-specific tokenizer is separately approved. Missing usage is `unavailable` and remains null, never zero.
- Cost/pricing uses deterministic fixed-point integer arithmetic only. No floating-point price/cost arithmetic is permitted. Database price scale, rounding rule and currency representation are defined in §8 before any migration is written.
- Connectivity tests prefer a non-billable authentication/metadata endpoint where supported. If generation is required, the UI must disclose possible charges and obtain explicit confirmation before enqueueing the test job.
- Begin with a curated, explicitly maintained model catalog. Do not silently refresh model metadata or change the configured default.
- Streaming, automatic provider failover, embeddings, multimodal generation and hard budget enforcement remain deferred.

## 1. Executive summary

M2 should add a small provider-independent Python service layer inside the existing FastAPI/worker application. Consumers depend on a `ModelGateway` contract, while provider adapters translate normalized requests to vendor APIs. Provider configuration and model metadata live in the existing SQLite database; provider credentials live only in an OS credential store behind a `SecretStore` interface. Gateway calls write one durable usage record per actual attempt, including provider-reported or unavailable usage and the price snapshot used for accounting.

The gateway does not own scheduling, retries across jobs, or a new event/queue system. Long-running or user-visible generation happens inside the existing M1 worker and uses its job lease, cancellation, checkpoints, logs, and retry policy. The first M2 release should support non-streaming text generation and connectivity testing through the configured adapters. Streaming, automatic provider failover, embeddings, image/audio generation, and cloud secret stores are deferred.

The first implementation should establish contracts and a fail-closed Windows Credential Manager adapter before enabling a paid provider. Gemini and OpenRouter are candidate adapters identified in the current architecture; their exact API features and pricing must be represented as provider/model metadata, not assumed by consumers or hardcoded into application modules.

## 2. Current architecture findings (verified)

These are observations from the inspected baseline, not proposed features:

| Area | Verified implementation | Source |
|---|---|---|
| Runtime and dependency wiring | FastAPI `create_app()` builds `Settings`, `DataLayout`, `Database`, `JobQueue`, and a handler registry in its lifespan and attaches them to `app.state`. The worker separately opens the same database, builds the same default handler registry and runs `JobRunner`. | `backend/app/main.py`, `backend/app/worker.py`, `backend/app/jobs/catalog.py` |
| Configuration | Pydantic Settings reads `STUDIO_*` environment variables. Settings are frozen and documented as non-secret; no user-editable provider settings service exists. | `backend/app/config.py` |
| Database | One local SQLite database shared by API and worker; SQLAlchemy 2.0, Alembic, WAL, foreign keys, 10-second busy timeout, `BEGIN IMMEDIATE` for writes. Startup checks migration head and refuses to upgrade an existing database. | `backend/app/db/engine.py`, `backend/app/db/schema.py`, `backend/app/db/migrations/` |
| Existing tables | `settings` stores JSON non-secret values. M1 has `jobs`, `job_steps`, and `job_logs`; job payloads/results are strict-model validated/redacted and job steps can checkpoint hashed outputs. | `backend/app/db/models.py`, `backend/app/db/migrations/versions/0001_baseline.py`, `0002_jobs.py`, `backend/app/jobs/runtime.py` |
| Queue/runtime | `JobRunner` claims jobs into configured heavy/light slots, renews leases, reacts to cancellation and shutdown, and waits for thread-backed operations. Gateway work can be a normal job handler; there is no AI job or gateway today. | `backend/app/jobs/runtime.py`, `backend/app/jobs/queue.py`, `backend/app/jobs/catalog.py` |
| HTTP security | API middleware validates loopback Host, Origin, same-origin Fetch Metadata for session bootstrap, and per-install `X-Studio-Token`; writes require JSON. CORS is not enabled. This token is not an AI provider key. | `backend/app/security/local_auth.py`, `backend/app/main.py` |
| Secret/log handling | `SecretRedactor` handles known credential shapes and recursively redacts structures; logging supports known secrets passed to `configure_logging`. Current app startup does not load provider credentials or pass them to logging. Provider adapters must therefore sanitize errors at source and must not rely on generic exception text being safe. | `backend/app/runtime/logging_setup.py`, `backend/app/jobs/queue.py`, `backend/app/api/jobs.py` |
| Filesystem security | DATA_ROOT is checked for links/reparse points; root and sensitive-folder ACLs are validated on Windows before application data is used. The database, backups, logs and session token are kept under this root. | `backend/app/storage/paths.py`, `backend/app/storage/acl.py` |
| Frontend conventions | React + TypeScript + Vite, React Router, TanStack Query. `SettingsPage.tsx` is the current diagnostics/backup surface. API types are generated from backend OpenAPI into `frontend/src/api/schema.d.ts`; `apiGet`/`apiPost` attach the local session token and expose `ApiError`. | `frontend/src/pages/SettingsPage.tsx`, `frontend/src/api/client.ts`, `frontend/src/api/queries.ts`, `frontend/package.json`, `frontend/src/api/schema.d.ts` |
| Tests | Pytest tests backend services and APIs; tests compare fresh/upgraded schema with SQLAlchemy models. Vitest covers frontend pages and API client. A fake API is available to component tests. | `backend/tests/`, `backend/tests/test_db_baseline.py`, `frontend/src/**/*.test.tsx`, `frontend/src/test/fakeApi.ts` |

There is no provider adapter, model registry, secret store, AI endpoint, cost ledger, project entity, or event outbox in the inspected M1 application code. The project architecture describes AI providers as M2 work. Do not assume archived Phase 0 proposals are implemented.

## 3. Goals and non-goals

### Goals

- Keep Research, Script, and future production code independent of vendor SDKs and provider-specific response objects.
- Configure more than one provider, but make routing explicit and auditable. One selected default model is sufficient for the first release.
- Keep raw credentials out of SQLite, ordinary files, logs, job payloads/results, API responses, browser storage, and frontend query caches.
- Persist provider-reported usage and explicit price evidence to calculate costs without inventing prices or token counts.
- Run expensive/long operations through M1 jobs, with safe timeout/cancel/retry boundaries.
- Preserve the current local-first, single-user, single-database design and Windows filesystem protections.

### Non-goals for M2

- Autonomous agent orchestration, Research Studio, Script Studio, media timeline/rendering, YouTube upload, or any publish action.
- Silent fallback, automatic model routing based on prompt content, or provider cascades.
- A second queue, Redis, Celery, microservices, Kubernetes, cloud-only secret dependency, or distributed multi-user tenancy.
- Streaming UX, tool/function calling, multimodal generation, embeddings, fine-tuning, batch APIs, or provider-specific agents.
- Exact billing guarantees. The app ledger is an auditable local estimate/reconciliation record; the provider account remains billing authority.

## 4. Proposed architecture and responsibilities

Keep modules under `backend/app/ai/` and use existing app-state composition. Suggested layout:

```text
backend/app/ai/
  contracts.py       normalized request/response and capability models
  errors.py          safe gateway error taxonomy
  gateway.py         ModelGateway orchestration, timeout boundary and ledger call
  manager.py         enabled providers, models, defaults, adapter construction
  pricing.py         validated model price metadata and cost calculation
  secrets.py         SecretStore protocol and Windows Credential Manager adapter
  adapters/
    base.py          ProviderAdapter protocol
    gemini.py        Google Gemini adapter
    openrouter.py    OpenRouter adapter
  service.py         application use cases (configuration, keys, test, usage)
```

`api/ai.py` should only validate HTTP contracts and call `request.app.state.ai_service`. `main.py` and `worker.py` should use a shared composition helper so adapter registration, secret-store choice and model registry do not diverge across processes. That helper must not introduce a second database or lifecycle manager. The API owns user configuration endpoints. Both processes may read configuration; only the worker performs production generation. A direct connectivity test is a bounded M1 job so it is visible, cancellable and logged consistently.

```mermaid
flowchart LR
  UI[Settings: React + TanStack Query] -->|local authenticated REST| API[FastAPI AI routes]
  API --> SVC[AI application service]
  SVC --> DB[(Existing SQLite / Alembic)]
  SVC --> VAULT[SecretStore interface]
  JOBAPI[Future module / job handler] --> GW[ModelGateway]
  WORKER[M1 JobRunner] --> JOBAPI
  GW --> MAN[ProviderManager + model registry]
  MAN --> AD[ProviderAdapter]
  AD -->|HTTPS| PROVIDER[Configured AI provider]
  GW --> LEDGER[Usage ledger]
  LEDGER --> DB
  VAULT --> OS[Windows Credential Manager]
```

### Component rules

- **Gateway:** accepts a normalized request plus explicit provider/model or a resolved default; validates requested capability; applies a single-call timeout; normalizes response and usage; writes a ledger attempt. It does not choose a vendor implicitly.
- **Provider manager:** loads enabled provider configuration and model records, resolves explicit/default selection, validates adapter availability. It must reject stale/disabled model selections rather than silently substituting another model.
- **Adapters:** perform HTTP/API translation only. They do not read Settings pages, access SQLite, create jobs, decide policy, or calculate business workflow state.
- **AI service:** coordinates configuration CRUD, connectivity-test job creation, key operations, and aggregate usage reads.
- **SecretStore:** stores opaque references in SQLite and values in OS credential storage. Only backend code handling an outbound request may request a secret value, and it must discard references promptly.
- **Cost ledger:** append-only attempt records. Corrections/reconciliation append a linked adjustment or update only a still-unfinalized record under a transaction; never silently overwrite provider-reported facts.

## 5. Provider adapter and normalized contracts

Use Pydantic strict models (`extra="forbid"`) for boundary validation and typed Python protocols. Initial capability is text generation only.

```python
class ProviderAdapter(Protocol):
    provider_id: str
    async def generate(self, request: GenerationRequest, model: ModelInfo, *, api_key: SecretStr,
                       timeout_seconds: float) -> ProviderResponse: ...
    async def test_connection(self, *, api_key: SecretStr,
                              timeout_seconds: float) -> ProviderHealth: ...

class ModelGateway(Protocol):
    async def generate(self, request: GenerationRequest, *, attribution: UsageAttribution,
                       idempotency_key: str) -> GenerationResult: ...
```

`GenerationRequest` should contain model reference, system/user messages, optional temperature and max output tokens. M2 should exclude arbitrary tool schemas, dynamic provider discovery, and raw provider JSON. Validate text/limits before dispatch; keep prompts out of ordinary logs and ledger rows. Prompt/completion fields are excluded from model representations and generic JSON serialization. `ProviderResponse` should normalize text, provider request ID, finish reason, and optional input/output/cached token counts, while retaining only minimal provider metadata necessary for error support. Adapter responses with missing usage are valid but marked unavailable. `ModelInfo` carries the application's stable model reference separately from the provider-native `provider_model_id` needed by the selected adapter. The adapter credential argument uses a masked secret value type and is not part of request/response models.

Adapter contract requirements:

- Provider/model identifiers are stable lowercase IDs owned by the app; display names are metadata.
- Provider-specific request construction and response parsing remain inside the adapter.
- HTTP client uses TLS verification, bounded connect/read/overall timeouts, no redirects to a different host with credentials, and does not log headers or request bodies.
- One adapter invocation is one billable attempt. It returns either a normalized response or a typed `ProviderError`; never return raw SDK exceptions to the app layer.
- Provider-specific fields not understood by the gateway are not persisted by default.

### Streaming decision

Defer streaming. Current M1 API and UI conventions are request/response polling and job status/log polling. Streaming would add partial-output persistence, disconnect semantics, token-by-token accounting, cancellation races, and a new transport path before a complete M2 consumer exists. Start with final responses stored as hashed job artifacts/checkpoints where needed. Reconsider streaming when Script Studio has a measured UX requirement; use job log/progress events for coarse progress meanwhile.

## 6. Provider manager and model registry

Provider configuration is separate from model metadata. At least two provider adapters may be registered, each independently enabled/disabled. Configuration fields are allowlisted and provider-specific non-secret values are typed JSON (for example API base URL only if product policy explicitly permits custom endpoints). Do not permit arbitrary endpoint URLs in M2: they create SSRF, credential exfiltration and DNS-rebinding risks. Adapter endpoints should be fixed constants or constrained to provider-owned HTTPS hosts.

Model record fields include provider ID, provider model ID, display name, enabled/available state, supported input/output modalities, context window (nullable), max output tokens (nullable), feature flags, source of metadata, last validation time, and optional configured price metadata. Unknown limits remain `null`; no fallback assumptions. M2 begins with a curated, explicitly maintained model catalog. Do not call provider list/discovery endpoints as a background refresh and do not change the default when catalog metadata changes. Catalog updates are explicit application changes with tests and a user-visible validation outcome. A default is a single `(provider_id, model_id)` reference and is valid only if both rows are enabled and text-generation capable.

Provider status should distinguish `not_configured`, `disabled`, `configured`, `last_test_succeeded`, and `last_test_failed` with timestamp and sanitized category. Health is the last bounded probe, not a continuously guaranteed availability promise. Do not probe in a background loop.

## 7. Secure API key storage and threat model

### Design

Define `SecretStore` with `put(reference, value)`, `get(reference)`, `delete(reference)`, and `contains(reference)`. SQLite stores only an opaque stable reference (random UUID-like value) and key metadata (`configured`, `updated_at`); it never stores even encrypted key bytes. The user enters a key once into an HTTPS-disabled local JSON write endpoint already protected by the M1 local token/Host/Origin controls. The service validates length/format conservatively, writes directly to the OS store, then returns only `{configured: true, updated_at: ...}`. GET/list APIs never include plaintext, prefix, suffix or reversible hint. Replacement is atomic from the app's perspective: write new credential under a new reference, transactionally switch reference, then remove old credential; on failure clean up the new credential and preserve old configuration.

On supported Windows installations, use Windows Credential Manager Generic Credentials (OS-protected storage) through a narrow adapter. The selected backend is pinned `pywin32==312`, imported explicitly as `win32cred`; it is a Windows-only dependency. Use `CredWrite`, `CredRead` and `CredDelete` with `CRED_TYPE_GENERIC`, reserved flags set to zero, and `CRED_PERSIST_LOCAL_MACHINE` (same user across logons on this computer). The stable target format is `GTA6MediaStudio:ai:v1:{provider_id}:{opaque_uuid_hex}`; it contains no key or account information. PyWin32 expects the credential blob as Unicode and the verified binding stores/returns UTF-16LE bytes. Reject NUL, encode/decode strictly as UTF-16LE without a terminator, and cap the encoded blob at the Windows API limit of 2,560 bytes. Do not use automatic keyring backend selection; reject fallback to plaintext/file-backed stores. Do not claim protection against malware running as the same Windows user, memory inspection while a request is active, or a compromised process.

Credential replacement is staged: write under a fresh opaque target, let the caller atomically activate its reference (Batch 3 metadata will provide that transaction), then delete the previous target. A failed write leaves the old target untouched. A declined activation cleans up the new target; if cleanup fails, report the still-active old reference and orphan reference. An uncertain activation preserves both credentials for reconciliation. If old-target cleanup fails after activation, report the new active reference and old stale reference. Deletion is idempotent for a missing target.

Backend verification sources: [Microsoft CREDENTIALW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/ns-wincred-credentialw) documents Generic Credentials, persistence values and the 2,560-byte blob maximum; [CredWriteW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-credwritew) documents create/replace behavior; [CredReadW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-credreadw) and [CredDeleteW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-creddeletew) document the read/delete calls. [PyPI pywin32](https://pypi.org/project/pywin32/) lists CPython 3.13 Windows wheels; Batch 2 additionally verified the installed `win32cred` module and the real write/read/delete path on Windows.

The `SecretStore` protocol makes future platform backends replaceable. On non-Windows systems, M2 must either implement and explicitly verify the native secure backend for that platform or fail closed with “secure credential storage unavailable”; no environment-variable, SQLite, config-file or plaintext fallback is allowed for production. Unit tests use an in-memory fake only, clearly marked test-only.

### Key lifecycle and leak controls

- Key create/replace body is write-only and is never echoed, included in validation errors, telemetry, event payloads, query cache, browser storage or job payloads.
- Key deletion removes both OS credential and reference metadata, with recoverable ordering and reconciliation for orphaned credentials. Missing credential on lookup is a safe configuration error, not a request to prompt in worker context.
- Never log provider request headers, full URLs with query strings, prompts, raw responses, or raw provider exceptions. Adapter errors map to fixed category/code plus optional safe provider request ID. Do not attach original exceptions as loggable causes.
- Mark key endpoints `Cache-Control: no-store`; limit body size, redact framework validation output, and ensure OpenAPI schema marks the input as write-only (the value may still appear in generated schema as a required string, never in responses).
- Use memory-only secret values; avoid `repr`, debug dumps and settings models containing credentials. The gateway must not serialize them into dataclasses, logs or exceptions.
- Provider connectivity tests may send a minimal fixed prompt only if the provider requires it; label possible billing to the user and ledger it. A health check must never echo the key or user prompt.

Threats addressed: accidental persistence/exposure, local cross-site API requests (existing M1 middleware), broad local account access (existing DATA_ROOT ACL policy), exception/header leakage, malformed provider payloads, and untrusted custom endpoint SSRF. Remaining trust boundary: code executing as the same user can access OS credentials while the application is running.

## 8. SQLite schema proposal

Add one Alembic revision after `0002`; update `backend/app/db/models.py` in the same implementation batch. Preserve the project invariant that model metadata and fresh/upgraded migrations match exactly. Keep database transactions short and never hold a write transaction while making network calls.

### `ai_providers`

- `id TEXT PRIMARY KEY` (stable adapter ID, e.g. `gemini`, `openrouter`)
- `enabled INTEGER NOT NULL CHECK (enabled IN (0,1))`
- `config_json TEXT NOT NULL CHECK (json_valid(config_json))` (non-secret, strict provider config)
- `secret_ref TEXT NULL UNIQUE` (opaque OS-store reference only)
- `key_updated_at TEXT NULL` (UTC fixed-width format matching existing `UTCDateTime` convention)
- `last_test_status TEXT NULL CHECK (...)`, `last_tested_at TEXT NULL`, `last_test_error_code TEXT NULL`
- `created_at`, `updated_at` UTC timestamps

The initial schema bounds `last_test_status` to `succeeded` or `failed`; a null status means no recorded test. A recorded result requires `last_tested_at`, and only a failed result carries `last_test_error_code`. `secret_ref` stores only the 32-character lowercase hex UUID component from `SecretReference.opaque_id`, not its Credential Manager target name or serialized object.

### `ai_models`

- `id TEXT PRIMARY KEY` (app-stable ID) and `provider_id TEXT NOT NULL REFERENCES ai_providers(id)`
- `provider_model_id TEXT NOT NULL`; `display_name TEXT NOT NULL`
- `enabled INTEGER NOT NULL CHECK (enabled IN (0,1))`; `availability TEXT NOT NULL CHECK (...)`
- `capabilities_json TEXT NOT NULL CHECK (json_valid(...))`; nullable `context_limit`, `max_output_tokens`
- `metadata_source TEXT NOT NULL CHECK (...)`, `last_validated_at TEXT NULL`
- nullable `input_price_nano_units_per_million`, `output_price_nano_units_per_million`, and `cached_input_price_nano_units_per_million` as SQLite `INTEGER`; `price_currency CHAR(3) NULL` containing an uppercase ISO 4217 code; `price_source TEXT NULL`; `price_effective_at TEXT NULL`
- `UNIQUE(provider_id, provider_model_id)` and index on `(provider_id, enabled)`

The initial allowed values are `availability IN ('available', 'unavailable', 'unknown')` and `metadata_source IN ('curated', 'provider_metadata')`. Price components may be independently unknown; if any component is present (including explicit zero), currency, non-empty source and effective timestamp are all required. If all components are unknown, all price metadata is null. The schema does not seed provider prices.

### `ai_defaults`

One-row settings table (`singleton_id INTEGER PRIMARY KEY CHECK(singleton_id=1)`, `model_id TEXT REFERENCES ai_models(id)`, `updated_at`). A foreign key plus service-level transaction verifies provider and model are enabled. No default row means generation is unavailable until configured.

### `ai_usage`

Append-only per outbound attempt:

- `id TEXT PRIMARY KEY` (gateway attempt UUID); `idempotency_key TEXT NOT NULL UNIQUE`
- `provider_id`, `model_id` foreign keys; `provider_request_id TEXT NULL`
- `requested_at TEXT NOT NULL`; `completed_at TEXT NULL`; `outcome TEXT NOT NULL CHECK (...)`; `error_category TEXT NULL`
- `input_tokens`, `output_tokens`, `cached_input_tokens INTEGER NULL CHECK (... >= 0)`
- `usage_source TEXT NOT NULL CHECK (usage_source IN ('provider_reported','unavailable'))` for initial M2; token estimates and an `estimated` usage source are deferred unless a maintained model-specific tokenizer is approved later
- `cost_nano_units INTEGER NULL CHECK (cost_nano_units >= 0)`, `currency CHAR(3) NULL` containing uppercase ISO 4217 code, `cost_source TEXT NOT NULL CHECK (...)`
- immutable price snapshot fields copied from configured model metadata at dispatch: input/output/cached unit price, currency, `price_effective_at`; never infer price from vendor identity
- `job_id TEXT NULL REFERENCES jobs(id)`, `project_id TEXT NULL` until a real projects table exists, `purpose TEXT NOT NULL`, `gateway_request_id TEXT NOT NULL`
- indexes `(requested_at)`, `(provider_id, requested_at)`, `(job_id, requested_at)`, `(project_id, requested_at)`

The schema bounds outcomes to `started`, `succeeded`, `failed`, `cancelled`, `timeout` or `unknown`; usage source to `provider_reported` or `unavailable`; and cost source to `configured_price`, `provider_reported` or `unavailable`. A `started` attempt has no completion timestamp; terminal outcomes have one. `unavailable` usage has null token counts; `provider_reported` usage has at least one explicit count, where zero remains a valid reported value. Unavailable cost has null amount and currency; a known cost has a non-negative integer amount and currency. A configured-price cost also requires its dispatch-time price snapshot and matching currency. Price snapshots follow the same all-metadata-or-all-null rule as model prices. Provider/model/default/usage/job foreign keys use SQLite's default restrictive delete behavior to preserve referenced configuration and audit history; there are no cascading deletes. The `project_id` attribution intentionally has no foreign key until a project table exists.

Use per-attempt idempotency key uniqueness to prevent duplicate local charging if a database write is retried. A provider may have processed a request even if the client timed out; that attempt is recorded as outcome `unknown`/`timeout` with usage unavailable and no invented zero-cost assertion. If usage arrives on a later provider reconciliation flow, add a linked adjustment/update with explicit source and timestamp. Do not automatically resubmit non-idempotent generation after an ambiguous timeout.

#### Fixed-point pricing representation (required before migration)

- Store each configured price as a non-negative SQLite `INTEGER` count of **nano-currency-units per 1,000,000 tokens**. Store a calculated amount as `cost_nano_units`: integer billionths (10⁻⁹) of the currency unit. Do not use `REAL`, Python `float`, SQLite floating-point expressions, or binary floating point for prices or costs.
- Store currency as exactly three uppercase letters from the ISO 4217 currency code set (for example `USD`). This is a currency identity, not a claim that all currencies have three minor decimal places; M2's ledger amount is always expressed at nano-unit precision. Never aggregate different codes or convert currencies.
- For counts and explicit configured prices, compute with Python integers. For a price `p` nano-units per million tokens and count `n`, raw amount is `p * n / 1_000_000` nano-units. Sum applicable input/output/cache components using integers, then round once to the nearest nano-unit using **round half up**: `(numerator + 500_000) // 1_000_000` for non-negative values. Reject/mark unavailable if an intermediate or final persisted value exceeds SQLite signed 64-bit range; never wrap or saturate silently.
- If cached input count is reported, a cached-input price must be explicitly configured to calculate the full input cost; otherwise cost is unknown. Missing usage or any required price makes cost `NULL`, not zero. An explicit provider price of zero is distinct from missing price. The captured per-attempt price snapshot includes scale, currency, source and effective timestamp.
- These are accounting estimates from configured prices and provider-reported counts, not a bill guarantee. No price table is bundled as fact. Provider-reported cost, if ever made available, is recorded with its source and does not overwrite the configured-price calculation silently.

## 9. Backend API contract proposal

All routes use `/api/v1/ai/...`, existing `LocalAccessMiddleware`, strict Pydantic models (`extra="forbid"`), response models, bounded strings/lists and no CORS. Use generic error envelope compatible with current `{detail: string}` behavior, with a future stable `{error: {code, message, fields?}}` only if introduced consistently. Never put secret values in `detail`.

| Method / path | Contract | Behavior / permission |
|---|---|---|
| `GET /ai/providers` | Provider summaries: id, name, enabled, configured, key state/update time, test state/time/error code, model counts. | Local authenticated read; no secret hints. |
| `PUT /ai/providers/{id}` | Strict non-secret provider config and enabled state. | Local authenticated write; provider ID must be registered. Reject unsupported config and endpoint overrides. |
| `PUT /ai/providers/{id}/key` | `{api_key: string}`; response contains only `configured`, `updated_at`. | Write-only, no-store, no echo. Replace key using staged reference switching. |
| `DELETE /ai/providers/{id}/key` | Empty response/summary. | Deletes OS credential and DB reference safely. |
| `GET /ai/models` | Filter by provider; normalized capability, limits, availability and configured price metadata. | Reads local registry, does not make network call. |
| `POST /ai/models/refresh` | Optional provider IDs. | If implemented in M2, enqueue normal `ai.refresh_models` job; no silent removal/default changes. Can be deferred if adapters ship with curated model metadata. |
| `PUT /ai/default-model` | `{model_id: string}`. | Validates enabled provider/model and text capability transactionally; returns selection. |
| `POST /ai/providers/{id}/test` | Optional model ID and explicit `confirm_possible_charge` for generation-backed tests. Response `{job_id, status_url}`. | Prefer a non-billable authentication/metadata endpoint. If generation is required, disclose that charges may apply and require explicit confirmation before enqueueing `ai.provider_test`; ledger every actual outbound attempt. Do not synchronously block API worker on provider I/O. |
| `GET /ai/usage` | `from`, `to`, optional provider/model/job/project, page limit/cursor. | Aggregates ledger rows; costs distinguish known totals from unknown/unpriced attempts. Prevent arbitrary SQL grouping. |
| `GET /ai/usage/summary` | Totals by date/provider/model, success/error counts, reported/unavailable usage and cost currency buckets. | Local read; currencies are never summed together. |

HTTP statuses: `404` unknown provider/model, `409` disabled/missing key/default invalid, `422` invalid fields, `429` local capacity/rate gate only if implemented, `502` sanitized provider failure for a bounded direct operation (prefer job status for tests), `503` secure secret backend unavailable. For job-based tests, provider failure is represented in the normal M1 job outcome with safe error category. Do not expose provider body or credentials.

Generated OpenAPI and `frontend/src/api/schema.d.ts` must be regenerated together for API changes using the existing `frontend` `gen:api` script and backend OpenAPI export convention. Contract tests should compare generated schema to backend OpenAPI.

## 10. Frontend UX specification

Extend `frontend/src/pages/SettingsPage.tsx` or add a routed `AIProvidersPage.tsx` consistent with existing sections and TanStack Query patterns. Add typed API methods/hooks in `frontend/src/api/client.ts` and `queries.ts`; use existing loading/error states and invalidation patterns.

The AI Providers screen should show provider cards with enable state, connection state and configured-key status; curated model rows with capability/limit metadata and user-configured price source; one default-model selector; a “Test connection” action that prefers a non-billable metadata/auth check and, if generation is required, discloses possible charges and requires explicit user confirmation before job creation; and usage summaries split by currency and known versus unknown cost. Key entry is a password input that is cleared on submit and never initialized from server data. Do not persist the key in localStorage, sessionStorage, URL, React Query cache, analytics or browser logs. “Replace key” and “Remove key” are explicit actions.

States: no secure credential backend, missing key, disabled provider, no default model, unsupported model, test queued/running/succeeded/failed, provider rate limited, timeout/unknown outcome, unpriced usage, usage not reported, and offline API. Error copy uses safe server error codes; retrying a connectivity test may bill again. The UI should not imply a model is available merely because its record exists.

## 11. M1 job integration and routing

The gateway is a library service, not a job system. Future production callers should enqueue work using the existing registry and let `JobRunner` claim/lease/recover it. Add only the M2 job types needed for observable work, initially `ai.provider_test`; do not expose generic arbitrary prompt execution as a public user-startable job.

Future script/research generation handlers call `ModelGateway` inside their existing job handler. Pass `job_id`, `project_id` when a real project model exists, stable `purpose`, a gateway request UUID, and per-attempt idempotency key to usage accounting. Do not put credentials or full prompts into job payload/results. If resumability is required, save normalized outputs as hashed M1 step artifacts, then persist only artifact references and sanitized result metadata.

Cancellation: propagate the M1 handler cancellation token/deadline to the adapter's HTTP client; close the request and wait for the client operation to stop before marking the job cancelled. Client cancellation cannot prove that a remote provider stopped generation or billing. Record the attempt outcome as cancelled/unknown if the provider did not return usage. Timeout applies to connect, read inactivity and total operation. M1 owns retries of a whole job; the gateway must not add hidden retries that multiply paid calls. A transient retry may occur only when it is safe and explicitly bounded by the adapter's classified error and caller policy. Default M2 behavior: no automatic retry for generation; expose retryable classification to the job layer, which may retry only known-not-accepted requests with idempotency protection.

Direct gateway calls are allowed only for bounded, non-generation local operations (for example resolving a configured model). Provider I/O from an HTTP request should be avoided; the connectivity test is queued. This keeps API availability independent of provider availability and uses the M1 job lifecycle.

## 12. Errors, timeout, rate limit and retry semantics

Normalize errors to fixed categories: `configuration`, `authentication`, `permission`, `rate_limited`, `timeout`, `connection`, `provider_unavailable`, `invalid_request`, `response_invalid`, `cancelled`, `unknown`. Persist category, safe status/code, and provider request ID only; cap lengths. No raw response body, stack trace, request URL query, prompt, or credential in `error_redacted`.

Rate-limit responses may provide a bounded `retry_after_seconds` hint. Do not sleep/retry inside the API process. For M1 jobs, honor only a validated bounded delay and existing lease/attempt budget; otherwise fail visibly with retryable category for user or queue policy. Avoid retry on auth/permission/invalid request errors. Avoid retry after ambiguous timeouts unless the provider documents idempotency and the same idempotency key is supported. Keep provider usage attempt ledger separate for every actual outbound attempt.

Model/provider health is best-effort metadata, not an admission guarantee. If the configured model becomes unavailable, fail with an actionable safe message; never switch to a different provider/model silently.

## 13. Cost accounting

Every gateway outbound attempt yields one ledger identity before the network call (state `started`), then exactly one terminal update/append outcome. A unique idempotency key protects local insertion from duplicate database writes; it does not guarantee provider-side deduplication. Separate provider `request_id` from local `gateway_request_id` and job id. Multiple retries are separate attempts, linked by `gateway_request_id` and attempt ordinal.

Record token counts only when provider-reported in the initial release; token estimation is deferred pending explicit approval of a maintained model-specific tokenizer. Preserve cached-token counts separately. Total tokens are derived as input plus output only when both reported counts are known; do not persist a redundant total. Use the dispatch-time price snapshot and provider-reported counts to calculate configured-price cost estimates. If cached input is reported, its explicit cached rate is required; without a reported cached count, the complete reported input count uses the ordinary input rate. Unknown usage or price means unknown cost. Currency totals are grouped, never converted without an explicit exchange-rate source and timestamp. A connectivity test is ledgered like any other request, with purpose `provider_test`.

Cost summaries must distinguish: provider-reported usage counts with configured-price estimates, attempts with unavailable usage, and attempts with no configured price. This supports future Budget Governor work without falsely claiming a hard spend cap in M2. Token-count estimates, budget reservations, hard limits, and invoice reconciliation are deferred unless independently approved as later scope.

## 14. Security considerations

- Extend existing local API controls; do not add permissive CORS or expose API keys to SPA responses.
- Restrict provider IDs and adapter endpoints to compiled allowlists to prevent SSRF and credential forwarding to arbitrary hosts.
- Bound JSON request size, prompt size, response size, timeout, tokens, rate and provider error body parsing.
- Validate provider response JSON against normalized schemas and reject malformed/oversized responses.
- Key entry uses POST JSON with `Cache-Control: no-store`; mask UI field and clear it immediately after submit. Never place keys into job state, SQLite, diagnostics, crash reports or logs.
- Pin/lock dependencies and assess provider SDK vs direct HTTP client. Prefer a minimal maintained HTTP client already present or one additional dependency; avoid loading multiple vendor SDKs in API and worker. If SDKs are used, contract tests still verify redaction and no hidden retries.
- Ensure migration backups follow existing verified backup practice before non-initial migrations; migrations remain explicit, not run silently during startup.
- Preserve DATA_ROOT ACL, reparse-point validation, and private child folders. Credential Manager data is outside SQLite backup; document that a database restore may require re-entering provider keys.
- A compromised local account or same-user process can invoke the API and use configured keys. M2 is not a multi-user security boundary; provider quotas remain necessary.
- Never publish generated content. Human approval before publishing remains mandatory in later milestones.

## 15. Testing strategy (no paid calls)

- **Contract/unit:** strict request/response validation, capability and default resolution, adapter error normalization, timeout mapping, provider-ID allowlist, price arithmetic/rounding and unknown-cost behavior.
- **Adapter contracts:** shared fake transport tests for each adapter covering request mapping, malformed JSON, missing usage, provider request IDs, 401/403/429/5xx, redirects, timeout, oversized body, and proof that Authorization/prompt/raw body never appears in logs/errors.
- **HTTP integration:** mocked HTTP responses only; no real paid API calls. Verify the exact pinned API paths/headers without network dependency.
- **Secret store:** fake store lifecycle in portable tests; Windows integration tests against a uniquely named throwaway Credential Manager target where the environment permits. Verify replacement/deletion/orphan cleanup and fail-closed behavior when the configured backend is unavailable or a plaintext backend is selected. Never use real keys in CI.
- **Leak acceptance:** inject canary credentials in provider exception bodies/headers/URLs and assert absence in response, log files, job payload/result/error, database dumps and diagnostics. Test nested values and validation failures.
- **DB/migrations:** fresh and upgraded migration tests, model/migration drift, FK/check/index tests, append/idempotency uniqueness, transaction rollback, and database backup compatibility.
- **Gateway/job:** timeout/cancel tests, prove a cancelled request is not marked terminal while local client work is active, job lease remains held, no hidden retry happens, and every outbound attempt has exactly one ledger row. Simulate timeout after remote acceptance as `unknown`; do not claim no charge.
- **Frontend:** Vitest tests for provider list, secret field never prefilled/retained, key replacement/removal, validation/offline states, model default selection, test-job polling/link, currency-separated usage, and safe error display.
- **Acceptance:** all test suites use mock transport/fake credential store; no paid API call is required or allowed by default. Any opt-in live smoke test must be separately named, explicit and excluded from CI.

## 16–17. Implementation batches and execution order

Each batch should be a reviewable PR-sized unit. Keep the documented branch plan sequential; do not begin provider UI before the storage and contracts are reviewed.

### Batch 1 — Contracts, errors and design invariants

- **Scope:** normalized Pydantic models, adapter/gateway protocols, safe error taxonomy, capability and ID rules; no provider network code or API key storage.
- **Expected modules:** `backend/app/ai/contracts.py`, `errors.py`, `adapters/base.py`, unit tests under `backend/tests/ai/`.
- **Dependencies:** none beyond existing Pydantic/typing stack.
- **Tests:** strict schemas, unknown fields, limits, normalized error serialization.
- **Acceptance:** application-facing contract imports no vendor SDK and has no secret-bearing model in responses/log representations.
- **Security implications:** defines the boundary; ensure prompts and secret values are excluded from `repr` and serialization.

### Batch 2 — SecretStore and fail-closed Windows storage

- **Scope:** SecretStore protocol, approved Windows Credential Manager implementation, backend verification, safe key lifecycle service, fake test store.
- **Expected modules:** `backend/app/ai/secrets.py`, platform-specific helper, `backend/tests/ai/test_secrets.py`, Windows-only integration test.
- **Dependencies:** Batch 1; pywin32 is pinned as a Windows-only dependency and no keyring or alternate backend is selected.
- **Tests:** put/get/replace/delete, unavailable backend, forbidden plaintext fallback, orphan recovery, no key in exceptions/logs.
- **Acceptance:** supported Windows runtime can store/retrieve/delete a throwaway credential; unsupported runtime fails closed; SQLite/file inspection proves no key material persisted.
- **Security implications:** P1-sensitive. Require independent review of backend selection, target names, access boundary and canary leak tests before proceeding.

### Batch 3 — SQLite registry and migration

- **Scope:** provider/model/default/usage tables, SQLAlchemy models, Alembic migration and schema registration.
- **Expected files:** `backend/app/db/models.py`, new `backend/app/db/migrations/versions/0003_ai_gateway.py` (revision ID per repository convention), `backend/tests/test_db_baseline.py` extensions.
- **Dependencies:** Batch 1 data contracts; schema decisions in §8 finalized.
- **Tests:** fresh/upgraded schema parity, constraints/indexes/FKs, usage idempotency, rollback and verified backup-before-migration runbook.
- **Acceptance:** migration is additive, explicit, downgrade behavior documented/tested where safe, and startup still refuses non-head schema.
- **Security implications:** no key columns or prompt/body fields; only opaque secret reference and safe accounting metadata.

### Batch 4 — Gateway core, ledger and dependency wiring

- **Scope:** manager, normalized gateway execution, cost snapshot/accounting, timeout/error mapping, composition helper in API and worker. No frontend.
- **Expected files:** `backend/app/ai/gateway.py`, `manager.py`, `pricing.py`, `ledger.py`, `service.py`; focused wiring in `backend/app/main.py`, `backend/app/worker.py`, and `backend/app/jobs/runtime.py` so existing job handlers receive the same gateway. `ModelInfo` carries the provider-native model ID separately from the stable application model reference.
- **Dependencies:** Batches 1–3.
- **Tests:** fake adapters, exact-once ledger writes, unknown usage/cost, safe errors, timeout/no-hidden-retry; verify app and worker use same configuration semantics.
- **Acceptance:** fake provider can be called from a handler and audited in SQLite; API starts and works with no AI key configured.
- **Security implications:** keep secrets in transient call scope and sanitize adapter failures before they reach M1 logs/errors.

### Batch 5 — Google Gemini adapter, then OpenRouter

- **Scope:** ship the direct Google Gemini adapter first. Start OpenRouter only after Gemini contract tests pass and are independently reviewable.
- **Expected files:** `backend/app/ai/adapters/gemini.py`, then `openrouter.py`, lockfile only if needed, curated model catalog and mocked HTTP contract tests.
- **Dependencies:** Batch 4; verify vendor API docs and current pricing/model metadata at implementation time. No arbitrary endpoint URLs.
- **Tests:** all adapter contract cases in §15, no network/paid calls. Gemini test suite is the gate before OpenRouter work begins.
- **Acceptance:** Gemini request/response and usage mapping pass before OpenRouter starts; each adapter's model limits/capabilities are explicit or null, endpoint host constrained, redaction canary passes.
- **Security implications:** any SDK/HTTP behavior, redirects, retries and telemetry must be explicitly disabled or tested.
- **Gemini status (Batch 5 part 1, implemented):** `backend/app/ai/adapters/gemini.py` calls `POST https://generativelanguage.googleapis.com/v1beta/models/{code}:generateContent` with the key in the `x-goog-api-key` header (never in the URL), through `httpx` (promoted from a dev to a runtime dependency; same pinned 0.28.1) with no redirects, no retries, `trust_env=False`, TLS verification and bounded timeouts/body sizes. Connectivity tests use the read-only `GET /v1beta/models?pageSize=1` metadata call. Usage maps `promptTokenCount` → input, `candidatesTokenCount + thoughtsTokenCount` → output (thinking tokens are billed as output), `cachedContentTokenCount` → cached input; missing usage stays unavailable. A response whose `modelVersion` is not the requested model is rejected (Google documents automatic routing of retired models). The curated catalog (`backend/app/ai/catalog.py`) lists only verified Stable text models (`gemini-3.8-flash`, `gemini-3.5-flash-lite`) with limits and no prices; it is not written to SQLite. API and worker register the adapter via `default_adapters()`; `create_ai_runtime(adapters=None)` still registers none. OpenRouter has not started. Details: `M2_BATCH_5_GEMINI_IMPLEMENTATION_REPORT.md`.
- **OpenRouter status (Batch 5 part 2, implemented):** `backend/app/ai/adapters/openrouter.py` calls `POST https://openrouter.ai/api/v1/chat/completions` with `Authorization: Bearer` (never in the URL, no attribution headers), same HTTP policy as Gemini. Every request sets `provider.allow_fallbacks=false` and `provider.require_parameters=true` and never sends a `models` fallback list or `route`, so OpenRouter cannot silently switch the upstream provider or drop a parameter; a response naming a different model is rejected and OpenRouter routers (`openrouter/*`) are refused. Errors in HTTP 200 bodies are detected. Usage maps `prompt_tokens`/`completion_tokens`/`prompt_tokens_details.cached_tokens`; OpenRouter's `usage.cost` is not used (cost only from configured prices). Connectivity uses `GET /api/v1/key`. Catalog adds `nvidia/nemotron-3-ultra-550b-a55b:free` (listed free) and `openai/gpt-4o-mini` (paid), limits unknown, no prices. `default_adapters()` registers Gemini and OpenRouter. Details: `M2_BATCH_5_OPENROUTER_IMPLEMENTATION_REPORT.md`.

### Batch 6 — AI management API and M1 connectivity-test job

- **Scope:** provider/model/default/key/usage endpoints; `ai.provider_test` typed job and API state models; no generic prompt endpoint.
- **Expected files:** `backend/app/api/ai.py`, `backend/app/jobs/catalog.py`, typed handler module, models/openapi and API tests.
- **Dependencies:** Batches 2–5.
- **Tests:** auth, strict payloads, no key response, status/error mapping, disabled provider, test job cancellation and usage attribution.
- **Acceptance:** key is write-only; test job is visible in standard Jobs UI and ledger; provider outage does not take down API.
- **Security implications:** local auth is mandatory, no CORS changes, no raw provider content in responses.
- **Status (Batch 6, implemented):** `backend/app/api/ai.py` (`/api/v1/ai/...`: providers list/get/enable-disable, write-only key PUT/DELETE, curated+registered models, default model GET/PUT, provider test POST → 202 job, usage list with keyset cursor, usage summary per provider/model with one total per currency and unknown counts) over `backend/app/ai/admin.py`. `ai.provider_test` (`backend/app/jobs/ai_jobs.py`, light, `RetryPolicy.FAIL`, one attempt, not user-startable through `/api/v1/jobs`) carries only `provider_id` and `timeout_seconds`; the worker gateway (`SQLAlchemyModelGateway.test_provider`) reads the key from the SecretStore, writes one model-less `provider_test` ledger row and calls `adapter.test_connection()` once. Migration `0004` makes `ai_usage.model_id` nullable with CHECK `model_id IS NOT NULL OR purpose = 'provider_test'`. Enabling a provider registers its curated models with `availability = "unknown"` (no default set, no prices). Validation errors on AI routes omit submitted values. Details: `M2_BATCH_6_IMPLEMENTATION_REPORT.md`.

### Batch 7 — Settings UI and generated OpenAPI client

- **Scope:** provider management, key entry, default selection, test job link/status, usage/cost view and safe errors.
- **Expected files:** `frontend/src/pages/AIProvidersPage.tsx` or `SettingsPage.tsx`, `frontend/src/api/client.ts`, `queries.ts`, `schema.d.ts`, tests, router only if a new page is used.
- **Dependencies:** Batch 6 API contract frozen.
- **Tests:** Vitest UI states, never retain key, API client contract, generated schema sync, typecheck/lint/build.
- **Acceptance:** configured state is shown without a credential hint; sensitive values never enter frontend persistent storage; unknown cost is clearly differentiated.
- **Security implications:** write-only password input cleared on submit, no key in query/mutation result cache or browser console.
- **Status (Batch 7, implemented):** the AI Provider Manager module (`/providers`, `/providers/models`, `/providers/usage`; `frontend/src/pages/ai/`) uses the Batch 6 endpoints through `api/client.ts` and generated types. Keys are entered in a password input, sent by a plain request (not a React Query mutation, so no cached variables), and cleared after every attempt. Connection tests show the M1 job (polled with `useJob`), never retry automatically, and state that model availability is not checked. Models show availability exactly as returned (`unknown` after enabling); a default can be selected where the backend allows it and is shown as not usable until availability is `available`. Usage shows unknown tokens/costs as "unknown", totals per currency with exact fixed-point formatting. Settings links to the manager. Details: `M2_BATCH_7_IMPLEMENTATION_REPORT.md`.

### Batch 8 — Hardening and release gate

- **Carried in (from the independent Batch 6 audit, medium):** in `backend/app/jobs/ai_jobs.py` the provider's last-test status can be written after the gateway probe returns but before cancellation is checked, so a cancelled job may leave a recorded success/failure. Fixed in Batch 8.1 (status write refused inside the transaction when cancellation was requested; regression tests in `backend/tests/ai/test_provider_test_cancellation.py`); plan: `M2_BATCH_8_IMPLEMENTATION_PLAN.md`. **Batch 8.2 (implemented):** explicit `ai.model_check` job (`POST /api/v1/ai/models/check` `{model_id}` → 202) for Gemini models only. The worker gateway (`check_model`) reads the key from the SecretStore, writes one ledger row with purpose `model_check` and the real model ID (usage and cost NULL/unavailable), and calls Gemini `models.get` once, with no prompt. `available` means the metadata lists `generateContent`. This is metadata-confirmed only: it does not verify that this key or project may generate, nor quota or free-tier eligibility. `unavailable` means not available for text generation according to the last check. Its reason is reported in the `ai.model_check` result and log, not stored: `no_text_generation` when the model is listed without `generateContent`, or `not_found` only for a 404 with an explicit model-not-found code (`model_not_found` / `MODEL_NOT_FOUND`). API contract: `GET /api/v1/ai/models` exposes only the generic `availability`; the specific `reason` appears only in the `ai.model_check` job result and log. `ModelCheckResult` validates that `unavailable` carries a reason and `available` carries none. A generic, ambiguous or malformed 404, and every other failure, leaves availability unchanged (audit remediation, findings M1/M2). The answer is stored only if the job was not cancelled and the key did not change. Replacing or removing a key resets that provider's models to `unknown`. `ModelOut.last_validated_at` was added. A provider connectivity test never changes model availability. OpenRouter checks are refused (`409`). **Batch 8.3 (documented limitation):** official OpenRouter documentation does not establish that a model can be served under the adapter's mandatory `zdr: true` + `data_collection: deny` preferences. Its per-model endpoint metadata has no data-policy fields, and the ZDR endpoint list is not documented as authoritative or account-specific. So OpenRouter models stay `unknown` and cannot be used for generation in M2. No generation-backed check was added and the privacy preferences are unchanged; see `M2_BATCH_8_IMPLEMENTATION_REPORT.md` section 8.3. Also required before M2 release: full `scripts/check.ps1` and the schema/API-contract freshness check.

- **Scope:** end-to-end mocked workflow, threat review, performance bounds, migration/backup docs and M2 operational notes.
- **Expected files:** focused tests, `docs/ARCHITECTURE.md`, testing/security docs and remediation notes as needed.
- **Dependencies:** Batches 1–7.
- **Tests:** complete backend/frontend suite once, Windows secret-store test where available, leak scan, migration path from M1 DB, no-key startup and provider-offline startup.
- **Acceptance:** M2 criteria below all pass, with independent review of secret storage and actual no-plaintext artifacts.
- **Security implications:** no release on unsupported/fallback key store, unresolved leak, or unpriced usage represented as zero.

## 18. M2 acceptance criteria

1. A provider-neutral text-generation contract is used by all consumers; no consumer imports provider SDKs.
2. At least one provider adapter works through mocked contract tests; adding a second adapter requires no consumer changes.
3. Provider/model/default configuration is validated, persisted in SQLite, and never silently rerouted.
4. API keys can be added/replaced/deleted in an approved OS credential store; raw values never appear in SQLite, files, logs, API responses, job data, diagnostics or frontend persistence.
5. Unavailable/unsupported secure storage fails closed and cannot fall back to plaintext.
6. Every outbound provider attempt has one idempotent ledger record with safe outcome, attribution, provider-reported/unavailable usage labels and explicit price provenance.
7. Missing usage/pricing remains unknown, not zero; currencies are not combined across units.
8. Provider connectivity testing uses M1 job lifecycle; cancellation, timeout and failure are observable and do not interrupt unrelated jobs or API health.
9. No hidden automatic provider failover or duplicate paid retry occurs.
10. SQLite fresh/upgraded migrations match SQLAlchemy metadata, M0/M1 behavior remains intact, OpenAPI TypeScript is synchronized, and all tests run without paid API credentials.
11. Settings UX clearly communicates configured/test/default state, billing caveat, unknown cost and safe error category.
12. No publishing capability is introduced; later publishing remains gated by explicit human approval.

## 19. Risks, remaining implementation choices and assumptions

- **Credential backend/dependency:** Batch 2 selects pinned `pywin32==312` / `win32cred` on Windows and verifies the real Generic Credential lifecycle. No automatic keyring selection or plaintext fallback.
- **Provider order:** direct Google Gemini first; OpenRouter only after Gemini passes contract tests. No live key is needed for automated tests.
- **Price representation:** approved scale is integer nano-currency-units per million tokens and amount in integer nano-currency-units; use round half up and uppercase ISO 4217 currency codes as specified in §8. Price sources and current rates remain explicit configuration/catalog data, never assumed from code.
- **Usage estimates:** initial release records provider-reported counts only; missing counts are `unavailable`. No estimated token count without later approval of a maintained model-specific tokenizer.
- **Provider test cost:** prefer non-billable auth/metadata checks. A generation-backed test requires clear possible-charge disclosure and explicit confirmation before enqueueing.
- **Model metadata:** curated and explicitly maintained; no silent refresh or default mutation.
- **Windows support:** this project’s current security and process implementation are Windows-specific in critical areas. Other operating systems need explicit secure SecretStore backends or fail-closed behavior; do not imply portable secure storage by default.
- **Budget controls:** M2 cost ledger is accounting, not a hard budget governor. If hard per-job/project budgets are required before Research/Script work, scope them explicitly as a follow-on design before those consumers ship.
- **Job/project attribution:** M1 `jobs.project_id` is not yet a foreign key to a project model. Store nullable attribution until M3 introduces the authoritative project entity; avoid speculative project tables in M2.
- **Provider-side ambiguity:** local timeout/cancel cannot establish whether an upstream request was billed. Record unknown outcome and avoid blind retries.

## 20. Scope boundaries and deferred features

Defer streaming; automatic provider failover; embeddings; multimodal generation; tool calling; prompt/template version management; agent runtime; hard budget enforcement and admission reservations; token-count estimation; provider invoice import; exchange-rate conversion; cloud secret sync; multi-user accounts; provider-defined arbitrary HTTP endpoints; automatic model refresh; project entities (unless M3 is scheduled concurrently); event outbox/SSE/city visualization; and all publishing features. Preserve the existing architecture’s single local application, SQLite and M1 worker. Add no parallel queue, logging framework, settings abstraction or ORM/database layer.

---

**Approval note:** The product decisions above are approved. Implementation proceeds in the listed batches; Batch 1 does not resolve or implement Batch 2+ choices beyond recording the accepted direction.
