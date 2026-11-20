# M2 Batch 4 Implementation Report — Gateway Core, Usage Ledger and Wiring

**Starting SHA:** `70537036f9ea74294057a7c3033ed0e99fa0d963`
**Starting `origin/main`:** `48d503a0c1c63ccdcc40ad2eb3ecdba047e32ec9`
**Final implementation commit SHA:** reported in the delivery response (a containing commit cannot embed its own object ID)
**Branch:** `feature/m2-ai-provider-gateway`

## Components

- `ProviderManager` resolves the explicitly selected enabled provider/model, validates availability and capabilities, and binds only a matching registered adapter. It never changes provider/model implicitly.
- `SQLAlchemyModelGateway` validates the request and timeout, retrieves credentials only through Batch 2's `SecretStore`, creates the `started` usage row before calling the adapter, invokes the adapter once, normalizes errors, and finalizes the ledger.
- `UsageLedger` uses short, separate SQLite transactions for pre-dispatch insert and compare-and-set terminal update. A unique idempotency key prevents repeat dispatch; a duplicate key is refused before adapter invocation. It stores no prompts, completions, API keys or raw provider payloads.
- `pricing.py` calculates only from provider-reported counts and captured integer prices. It uses integer numerator arithmetic, a single round-half-up step, and SQLite signed-64-bit overflow checks. Missing usage/rates or a missing required cached-input rate produce NULL cost, not zero. Currency is copied only for a known cost.
- `create_ai_runtime()` is shared by API and worker. API lifespan exposes its gateway in app state; the existing M1 `JobRunner` passes that same protocol to `JobContext` for future AI handlers. Startup does not instantiate Credential Manager or require a configured provider.
- `ModelInfo` now carries `provider_model_id` separately from its application-stable model reference. The adapter needs the native ID to make the request; neither ID is a secret.
- `AIUsage.total_tokens` is derived only when both input and output counts are known; it is not redundantly stored in SQLite.

No migration or Batch 3 table changed. Existing M1 queue and JobRunner remain the only job system. The runtime adapter registry is empty by default; tests inject a fake adapter. There are no Gemini/OpenRouter adapters, provider network calls, API routes, connectivity jobs, frontend changes, streaming, retries or failover in this batch.

## Security and accounting decisions

The only credential path is the existing SecretStore and masked `SecretStr`. Secret-store creation is lazy so an unconfigured application starts normally. Credential/store errors map to fixed safe provider errors. Raw adapter exceptions are suppressed and mapped to the fixed `unknown` category; logs and ledger rows never receive raw error text. Provider request IDs are stored only after contract validation. No prompt or completion is included in database rows.

The ledger records generation attempts before provider dispatch, then one compare-and-set terminal outcome. Failed, timed-out, unknown and cancelled attempts have unavailable usage/cost unless a normalized successful response reported usage. Idempotency protects local insertion only; it does not assert provider-side deduplication. Retries and failover are absent.

For cost calculation, a missing reported cached-token count leaves input count priced at the ordinary input rate. When cached tokens are reported, a cached rate is required if that count is nonzero; cached tokens are removed from ordinary input before applying the cached rate. Missing input/output counts, required prices or out-of-range arithmetic yields unknown cost.

## Verification

- Focused command: `uv run --frozen --extra dev pytest tests/ai/test_gateway.py tests/ai/test_contracts.py tests/ai/test_secrets.py tests/test_ai_schema.py tests/test_db_baseline.py -q -p no:cacheprovider` — **93 passed, 1 warning** (upstream Starlette/AnyIO deprecation).
- Full backend command: `uv run --frozen --extra dev pytest -q -p no:cacheprovider` — **313 passed, 7 skipped, 1 warning in 72.28s**. Skips: opt-in Credential Manager test; Windows symlink creation requiring privileges (`WinError 1314`); and opt-in Windows Job Object smoke tests.
- Integration coverage includes fake-adapter success/error/cancellation, provider/model validation, unknown usage/cost, exact fixed-point arithmetic/rounding/overflow, sequential and concurrent duplicate-idempotency prevention, no-provider API startup, worker startup without provider configuration, and gateway availability in the M1 job context.
- No real or paid provider API call was made. Frontend tests/typecheck were not run because no frontend files changed.
- `git diff --check` — **passed**.

## Files changed

- `backend/app/ai/contracts.py`
- `backend/app/ai/gateway.py`
- `backend/app/ai/ledger.py`
- `backend/app/ai/manager.py`
- `backend/app/ai/pricing.py`
- `backend/app/ai/service.py`
- `backend/app/db/models.py` (derived `total_tokens` property only; no schema change)
- `backend/app/jobs/runtime.py`
- `backend/app/main.py`
- `backend/app/worker.py`
- `backend/tests/ai/test_gateway.py`
- `backend/tests/test_ai_schema.py` (capability JSON fixture matches the normalized contract)
- `docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md` (verified provider-native model ID and accounting clarifications)
- `docs/roadmap/M2_BATCH_4_IMPLEMENTATION_REPORT.md`

## Remaining limitations and next-batch decision

No concrete adapter is registered, so calls fail safely until Batch 5 provides one. This batch does not implement provider connectivity-test dispatch; that remains a later job/API integration. Before Batch 6, resolve the schema/policy edge explicitly: `ai_usage.model_id` is NOT NULL, while the spec allows a provider connectivity test with no model ID. A model-less auth probe cannot be represented truthfully in this ledger as currently defined. Batch 6 must require an explicit/default model for such a test or obtain an approved additive schema change; this batch does not guess.

Failed local terminal persistence leaves the already committed attempt in `started` and returns a fixed accounting error to prevent silent success or automatic resend. Recovery/reconciliation of such interrupted attempts is later service behavior. Batch 5 has not started.
