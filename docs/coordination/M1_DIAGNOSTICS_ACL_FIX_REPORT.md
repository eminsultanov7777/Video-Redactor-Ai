# M1 Diagnostics ACL Fix Report

**Implementation commit:** `e720a6da7608d5f7fe4f9188dc47b30f4553efd9`  
**Base audited by this change:** `22948b6fdcce00a6647333ee90e6529f612aef33`  
**Branch:** `feature/m1-jobs`

## Root cause

Startup used the shared permitted-SID ACL assessment on `DATA_ROOT` and each sensitive subfolder. Diagnostics only returned `DataLayout.access_warnings()`, which checked `db`, `backups`, `logs`, and `run`, but did not assess the root itself. A non-inheriting allow ACE on the root could therefore be refused by startup while Diagnostics showed an empty warning map and the Settings page displayed a private status.

## Implementation

- Added `DataLayout.root_access_warnings()`. It calls the existing `assess_path()` ACL assessment used by startup and returns its messages; ACL read errors produce a warning. No second SID policy was introduced.
- Added the additive `disk.root_access_warnings: string[]` field to the diagnostics response. The existing `disk.access_warnings` field and its sensitive-subfolder semantics remain unchanged for API compatibility.
- Updated Settings to render separate “Data root access” and “Sensitive subfolder access” statuses.
- Regenerated `frontend/src/api/schema.d.ts` from the current OpenAPI output using the lockfile-pinned `openapi-typescript` 7.8.0.
- Added a real Windows API integration test in `backend/tests/test_diagnostics.py`. It first checks the `/api/v1/diagnostics` endpoint reports a private root, grants the existing BUILTIN Event Log Readers group (`S-1-5-32-573`) full access on the root with no inheritance flags using `icacls`, confirms Diagnostics reports the root SID while subfolder warnings remain empty, then confirms `DataLayout.ensure()` refuses the same root. It snapshots root/subfolder ACLs and directory entries after the grant and verifies refusal does not alter ACLs or create/modify sensitive folders.
- Added a frontend test that verifies root and sensitive-subfolder warnings render separately.

The integration test uses a real Windows group and Windows ACL APIs, not a mock. It asserts the created ACE has neither object-inherit nor container-inherit flags. The local built-in Event Log Readers group was available and the test passed on this host.

## Verification results

### Targeted checks before the full run

- `uv run --frozen --extra dev pytest -q -p no:cacheprovider tests/test_storage_security.py tests/test_diagnostics.py tests/test_acl.py`: **53 passed, 1 skipped**, 1 Starlette deprecation warning. Skip is the actual directory-symlink test (`WinError 1314`, insufficient Windows symlink privilege).
- `npx vitest run src/pages/jobs.test.tsx`: **5 passed**.
- First version of the integration test compared subfolder SDDL before the `icacls` grant. Windows updated inherited-control metadata on those descriptors when the parent ACL changed, even though the new ACE had no inheritance flags. The test was corrected to snapshot child ACLs after the root-only grant and compare them after startup refusal; the targeted rerun passed. This avoids attributing Windows inheritance bookkeeping to the refusal path.

### Full verification, run once after implementation

- Backend: `uv run --frozen --extra dev pytest -q -p no:cacheprovider` — **234 passed, 6 skipped**, 1 Starlette deprecation warning, 71.61 s. Five opt-in smoke tests were run separately; the real directory-symlink test was skipped for `WinError 1314`.
- Windows smoke: `$env:STUDIO_RUN_WINDOWS_SMOKE='1'; uv run --frozen --extra dev pytest tests/test_windows_job_smoke.py -q -p no:cacheprovider` — **5 passed in 5.90 s**.
- Frontend `npm test` — **12 passed**, 3 files.
- `npm run typecheck` — passed.
- `npm run lint` — passed.
- `npm run build` — passed (Vite 6.4.6 production build).
- `npm audit` — **0 vulnerabilities**.
- OpenAPI synchronization: regenerated OpenAPI from the backend, ran the pinned `openapi-typescript` generator, and compared normalized output with `frontend/src/api/schema.d.ts` — **identical**.
- Migration and M0 regression coverage ran as part of the backend suite and passed.

One initial OpenAPI synchronization command was invoked from the repository root rather than the backend/frontend project directories and failed to locate the Python module and temporary output. It changed no files; the command was rerun from the correct directories and passed.

## Remaining limitations

- The real directory-symlink creation test remains unverified on this host because Windows denied symlink creation (`WinError 1314`). Junction tests ran in the full suite; this fix does not change path handling.
- Existing `access_warnings` remains the sensitive-subfolder map; callers needing root privacy should use the new explicit `root_access_warnings` field.
- This change fixes Diagnostics visibility only. It does not change ACL policy, startup checks, or Windows effective-access semantics.

## Delivery

- Implementation and tests are one logical commit: `e720a6da7608d5f7fe4f9188dc47b30f4553efd9`.
- This report is a separate documentation-only commit so it can record the implementation SHA.
- No changes were made to `main`; PR #1 was not merged; history was not rewritten.
