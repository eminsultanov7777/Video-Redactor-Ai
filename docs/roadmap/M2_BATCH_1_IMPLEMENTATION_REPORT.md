# M2 Batch 1 Implementation Report

**Starting commit:** `bcae89efb0215803642600d7307f187864bed4a0`
**Starting `origin/main`:** `48d503a0c1c63ccdcc40ad2eb3ecdba047e32ec9`
**Scope:** strict AI contracts, provider error taxonomy and protocol only. No secret storage, migration, provider networking, API, frontend, runtime gateway, or cost ledger was added.

## Changes

- Added `backend/app/ai/contracts.py`: immutable, extra-forbid strict Pydantic contracts for provider/model IDs, capabilities, messages, model metadata, generation requests/responses, health, and usage attribution. It enforces message count/size, aggregate UTF-8 prompt bytes, output token limits, model/capability compatibility, timeout bounds and usage consistency. Prompt/completion text is excluded from repr and generic serialization.
- Added `backend/app/ai/errors.py`: fixed provider error categories and value-free public messages. Safe details contain only validated identifiers, category, retry metadata and normalized message.
- Added `backend/app/ai/adapters/base.py`: provider adapter and model gateway protocols. Credentials use Pydantic `SecretStr`; no adapter implementation or provider I/O exists.
- Added focused unit tests under `backend/tests/ai/`, including secret-safe repr/serialization, strict validation, size/token/capability checks and error safety.
- Updated `docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md` with approved provider order, explicit Windows credential backend evaluation, provider-reported-only usage, exact fixed-point scale/rounding/currency representation, connectivity-test billing confirmation, curated model catalog and deferred scope.

## Verification

- `uv run --frozen --extra dev pytest tests/ai -q -p no:cacheprovider` — **28 passed**.
- `uv run --frozen --extra dev pytest tests/test_api_security.py tests/test_jobs_api.py tests/test_job_runtime.py tests/test_db_baseline.py -q -p no:cacheprovider` — **67 passed**, with one upstream Starlette/AnyIO deprecation warning.

Automated tests use no paid provider calls. Batch 2 has not started.
