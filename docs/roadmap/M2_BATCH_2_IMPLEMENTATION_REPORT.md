# M2 Batch 2 Implementation Report — Secure SecretStore

**Starting SHA:** `5a08f1ba4fd35502c8083b6930034af385172065`
**Starting `origin/main`:** `48d503a0c1c63ccdcc40ad2eb3ecdba047e32ec9`
**Final commit SHA:** reported in the delivery response (the containing commit cannot embed its own object ID)
**Branch:** `feature/m2-ai-provider-gateway`

## Backend and API verification

Selected the explicitly imported **`pywin32==312` / `win32cred`** backend, with a `sys_platform == 'win32'` dependency marker. `uv.lock` resolves the CPython 3.13 Windows x64 wheel for this environment. Runtime inspection confirmed `win32cred` imports from the project virtual environment and exposes callable `CredWrite`, `CredRead`, and `CredDelete`, plus `CRED_TYPE_GENERIC=1` and `CRED_PERSIST_LOCAL_MACHINE=2`.

Microsoft documents the Generic Credential blob maximum as `5 * 512` bytes (2,560), the supported persistence options, and create/replace semantics for `CredWrite`: [CREDENTIALW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/ns-wincred-credentialw), [CredWriteW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-credwritew), [CredReadW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-credreadw), and [CredDeleteW](https://learn.microsoft.com/en-us/windows/win32/api/wincred/nf-wincred-creddeletew). PyPI lists the CPython 3.13 Windows wheels for pywin32 312: [pywin32 on PyPI](https://pypi.org/project/pywin32/).

Real throwaway testing established that this pywin32 binding expects `CredentialBlob` as Python Unicode and returns UTF-16LE bytes on read. The first integration attempt used bytes on write and failed with a sanitized operation error; the implementation was corrected to pass Unicode, strictly encode/decode UTF-16LE, and check the 2,560-byte API limit. The final opt-in Windows integration passed, including direct read-back of Generic type and persistence.

## Storage and lifecycle behavior

- Target: `GTA6MediaStudio:ai:v1:{provider_id}:{uuid_hex}`. Provider ID is validated; opaque ID is a UUID. Target includes no key, account name or user input.
- Credential type: `CRED_TYPE_GENERIC`; persistence: `CRED_PERSIST_LOCAL_MACHINE`, available across logon sessions for the same user on that computer. Reserved API flags are zero.
- Credential text uses strict UTF-16LE, no BOM or terminator; NUL and empty values are rejected. Encoded bytes may not exceed 2,560.
- Unsupported OS, missing `win32cred`, or any OS API failure returns fixed safe exceptions. The production factory creates only the Windows implementation; no keyring, environment, SQLite, settings or file fallback exists.
- `SecretReference` contains only provider ID and UUID. `SecretStr` masks normal representation/serialization. OS exceptions and backend details are suppressed.
- Replacement writes a new unique target before the caller activates its reference. A failed write preserves the old key. A declined activation removes the new key; if cleanup fails, the exception identifies the still-active old ref and orphan ref. If activation is uncertain, both are preserved. After activation, an old-key deletion failure identifies the new active ref and stale old ref. Missing-key deletion is idempotent.
- The fake store is located only in `backend/tests/ai/fakes.py`; production selection never imports or selects it.

## Files changed

- `backend/app/ai/secrets.py`
- `backend/tests/ai/fakes.py`
- `backend/tests/ai/test_secrets.py`
- `backend/tests/ai/test_windows_secret_store_integration.py`
- `backend/pyproject.toml`
- `backend/uv.lock`
- `docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md`
- `docs/roadmap/M2_BATCH_2_IMPLEMENTATION_REPORT.md`

## Verification

- Focused SecretStore/contracts suite: `uv run --frozen --extra dev pytest tests/ai/test_secrets.py tests/ai/test_contracts.py tests/ai/test_windows_secret_store_integration.py -q -p no:cacheprovider` — **51 passed, 1 skipped** (the skip is the opt-in Windows integration when the variable is not set).
- Real Windows Credential Manager integration: `$env:STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION='1'; uv run --frozen --extra dev pytest tests/ai/test_windows_secret_store_integration.py -q -p no:cacheprovider` — **1 passed**. It used unique throwaway credentials and cleanup in `finally`; no provider API key or paid API call was used.
- Relevant existing backend regressions: `uv run --frozen --extra dev pytest tests/test_api_security.py tests/test_logging.py tests/test_storage_security.py tests/test_paths.py tests/test_jobs_api.py tests/test_job_runtime.py tests/test_db_baseline.py -q -p no:cacheprovider` — **127 passed, 1 skipped**, with one upstream Starlette/AnyIO deprecation warning. The skip was the symlink privilege test (Windows `WinError 1314`).
- Complete backend suite: `uv run --frozen --extra dev pytest -q -p no:cacheprovider` — **285 passed, 7 skipped, 1 warning in 71.34s**. Skips were opt-in Credential Manager, symlink ACL due `WinError 1314`, and opt-in Windows Job Object smoke tests. The actual Credential Manager integration passed separately above.
- `git diff --check` — **passed**.

## Remaining risks

Credential Manager protects credentials at the OS/user boundary; this does not protect against same-user malware or a compromised running process. Crash/commit ambiguity during replacement can leave an extra credential; the lifecycle reports/preserves both rather than risking deletion of the active credential. Batch 3 metadata reconciliation must handle those explicit orphan/stale-reference states.

Batch 3 has not started.
