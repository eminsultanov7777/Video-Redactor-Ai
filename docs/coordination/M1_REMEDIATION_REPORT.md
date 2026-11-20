# M1 Remediation Report — PR #1

Response to the independent Codex audit of PR #1 (`docs/coordination/CODEX_REPORT.md`
in the audit worktree; verdict **BLOCK** at `a8684ca`). One consolidated pass on
`feature/m1-jobs`. No rebase, no force push, no history rewritten, `main` untouched.

## 1. Git reconciliation

| | |
|---|---|
| Audited head | `a8684ca328029fccee83e9682b90578a7f8e1708` |
| Base (`origin/main`) | `4ee06aee6a51044b21f0695e4e38f435dc4a9404` |
| Merge commit | `23623f9` — `Merge origin/main into feature/m1-jobs` (normal merge, two parents) |
| Merge parents | `a8684ca` (feature) and `4ee06ae` (main): both histories are in the graph |
| Conflict | add/add in `backend/app/storage/paths.py` |
| Resolution | Main's copy was byte-identical to the feature branch's original `d5093fe` copy; the feature copy only adds the M1 access-list code, so the feature version was kept. The DATA_ROOT reparse-point correction follows in `3b925bb`. |

## 2. Findings and resolutions

| # | Codex finding | Resolution | Commit | Files |
|---|---|---|---|---|
| P1 | Thread-backed work continues after cancellation/shutdown | Thread work is never abandoned. `JobContext.run_blocking` runs a side effect to completion and defers any stop to the next check point (end of the step); every runtime queue call goes through `run_owned_thread`, which waits for its thread before propagating a cancellation. The job keeps its slot, and the lease keeper keeps renewing until the handler has really stopped, so neither the restart rule nor a retry can overlap the operation. The job becomes `cancelled` only after the side effect completed; the completed step is recorded truthfully. Shutdown waits for the work, then hands the lease back. | `cfc090a` | `backend/app/jobs/runtime.py`, `backend/app/jobs/handlers.py` |
| P1 | Vite dev server vulnerable | Vite 6.3.5 → 6.4.6 | `07d8cbf` | `frontend/package.json`, `frontend/package-lock.json` |
| P1 | DATA_ROOT junction resolved away before validation | The configured path is checked component by component *before* resolving: any junction or symlink in the path, or any reparse point as the root, is rejected (`UnsafeDataRootError`). `ensure()` checks again immediately before and after creating the root and requires it to still resolve to the same place; data folders that are links are rejected before and after `mkdir`. A root that did not exist always gets the private ACL. | `3b925bb` | `backend/app/storage/paths.py` |
| P1 | ACL parser misses conditional allow ACEs | Replaced SDDL pattern matching with typed parsing of the binary security descriptor returned by Windows (allow/deny, object, callback/conditional incl. `XA`/`ZA`, inherited, inherit-only). Fails closed: every broad allow is reported (conditional / contents-only marked); deny ACEs never cancel a warning; NULL DACL, unrecognised ACE types and malformed descriptors are reported as "requires review", never private. | `3b925bb` | `backend/app/storage/acl.py` |
| P2 | Backup checkpoint has no hashed artifact | New `JobContext.artifact_step`: the backup file's path, SHA-256 and size are stored with the step. On resume the artifact is reused only if it exists, matches its hash and passes `verify_backup`; otherwise a new verified backup is made. The job result returns the artifact identity (`path`, `sha256`, `size_bytes`, `reused`). | `cfc090a` | `backend/app/jobs/runtime.py`, `backend/app/jobs/handlers.py` |
| P2 | No strict payload/result schema; key-only secret filtering | Every job type declares strict (`extra="forbid"`) input and result models; invalid input is rejected at enqueue (API 422 naming field locations, never values); a handler returning another type fails the job. Credentials are refused anywhere in a payload: secret-named keys and credential-looking values, nested in dicts/lists. Results are redacted recursively before storage; payloads, results, errors and log lines are redacted again on API output. The shared redactor gained private keys, JWTs, Google/GitHub/Slack/AWS/provider keys, Bearer/Basic, `key=value`, URL credentials. | `cfc090a` | `backend/app/jobs/runtime.py`, `catalog.py`, `handlers.py`, `queue.py`, `backend/app/api/jobs.py`, `backend/app/runtime/logging_setup.py` |
| P2 | Vulnerable frontend dependency tree | react-router 7.6.2 → 7.18.6; typescript-eslint 8.34.0 → 8.73.0; @vitejs/plugin-react 4.5.2 → 4.7.0; **Vitest 3.2.3 → 4.1.12** (see §5) | `07d8cbf` | `frontend/package.json`, `frontend/package-lock.json` |
| P2 | Dev launcher passes full environment to children | Per-child allowlist: Windows basics; `STUDIO_*` setting names (derived from `Settings`) for Python children; only `STUDIO_API_URL` for Vite. | `546e632` | `backend/app/dev.py` |
| P3 | Timestamp-only pagination cursor | Composite `(created_at, id)` cursor (`cursor` / `next_cursor`) with matching keyset predicate and `(created_at DESC, id DESC)` ordering. | `cfc090a` | `backend/app/jobs/queue.py`, `backend/app/api/jobs.py`, `frontend/src/api/schema.d.ts` |
| — | (own) Unfinished step of a stopped job displayed as "running" | Shown as "stopped before it finished". | `4270e4f` | `frontend/src/pages/JobDetailPage.tsx` |

## 3. Regression tests added

- **Cancellation** (`backend/tests/test_job_cancellation.py`, deterministic with `threading.Event`):
  `test_user_cancel_waits_for_the_thread_and_keeps_the_job_owned` (status stays running, slot held,
  lease renewed past its 2 s length, restart rule and retry cannot overlap, side effect precedes
  `finished_at`, step recorded), `test_worker_shutdown_waits_for_the_thread_then_hands_the_job_back`
  (shutdown blocks until the thread ends, lease handed back, resumed attempt does not repeat the
  side effect), `test_cancelling_a_real_backup_never_reports_cancelled_before_the_backup_is_done`.
- **Backup checkpoint** (`test_job_handlers.py`): artifact identity bound to the step and result;
  resumed backup reuses a verified artifact; missing, corrupted, and manifest-removed artifacts are
  never accepted (a new verified backup replaces them); wrong result type fails the job.
- **Strict contracts and redaction** (`test_jobs_api.py`, `test_job_handlers.py`): unexpected fields
  and credentials under ordinary keys rejected without echoing them; credentials nested in lists /
  dicts / URLs never reach the queue; results, errors and logs redacted on output; invalid input
  rejected at enqueue.
- **Pagination**: `test_paging_never_skips_or_repeats_jobs_that_share_a_timestamp` (7 jobs, one
  timestamp, pages of 3); cursor round trip and invalid cursors (422).
- **DATA_ROOT** (`test_storage_security.py`): junction root (target untouched), root beneath a
  junction, symlink root (real test — skipped here, see §8), symlink logic with stubbed detection,
  junction swapped in after validation, data folder replaced by a junction, new root initialised
  private.
- **ACL** (`test_storage_security.py`): ordinary `A`; conditional `XA`; callback-object `ZA`;
  object ACE with both GUIDs; inherited (`ID`) and inherit-only (`IO`); deny before / after allow;
  zero-mask allow; NULL DACL; unsupported ACE type `0x11`; four malformed descriptors; folder
  warnings include "requires review".
- **Dev environment** (`test_dev_launcher.py`): allowlist unit test with sentinel secrets; end-to-end
  launch proving a parent `OPENAI_API_KEY` never reaches a started child.
- **UI** (`jobs.test.tsx`): unfinished step of a failed job shown as stopped.

## 4. Test results (executed on `4270e4f`)

| Check | Command | Result |
|---|---|---|
| Backend suite | `uv run --frozen --extra dev pytest -q -p no:cacheprovider` | **209 passed, 6 skipped**, 1 warning (Starlette deprecation), 85.5 s |
| Windows smoke | `STUDIO_RUN_WINDOWS_SMOKE=1 uv run --frozen --extra dev pytest tests/test_windows_job_smoke.py -q -p no:cacheprovider` | **5 passed** |
| Frontend tests | `npm test` | **11 passed** (3 files) |
| Typecheck | `npm run typecheck` | passed |
| Lint | `npm run lint` | passed |
| Build | `npm run build` | passed (run before the last UI commit, on `07d8cbf`) |
| npm audit | `npm audit` | **found 0 vulnerabilities** |
| OpenAPI ↔ client | regenerate `openapi.json`, run `openapi-typescript`, compare with `frontend/src/api/schema.d.ts` | identical |

The 6 skipped backend tests are the 5 opt-in Windows smoke tests (run separately above, 5 passed)
and `test_a_symbolic_link_data_root_is_rejected`, which skips because this account cannot create
directory symbolic links (`WinError 1314`, no Developer Mode / symlink privilege).

## 5. npm audit

- Before: 12 findings (8 moderate, 2 high, 2 critical).
- After: **0 vulnerabilities**.
- Vitest: the audit report suggested Vitest 3.2.7, but at remediation time every Vitest 3.x release
  (3.2.7 included) is still in range of GHSA-82fw-gwwq-j7x9 / GHSA-qxg6-89mg-rqv8 (`@vitest/mocker`)
  and depends on a vulnerable tinypool (GHSA-85c8-ppgw-ccpr, GHSA-5gmw-xhrv-c9v3). Vitest 4.1.12
  (released 2026-10-15) is the smallest release that clears them, supports Vite 6 and no longer uses
  tinypool. It is a dev-only test tool; the existing tests needed no changes. All other upgrades stay
  within their current major version.

## 6. Migration compatibility

No schema change in this pass; the Alembic head remains `0002`. The suite (passed above) includes:
a fresh database built from the migrations compared field-for-field with the models (Alembic
`compare_metadata` plus CHECK constraint names); an upgrade from the committed M0 schema `0001` via
`python -m app db upgrade` (verified backup first, data kept, schema identical to the models); and a
full downgrade/upgrade cycle.

## 7. Head

- Code verified at `4270e4fdf1d8f7d9fd75b8cdf7a01c9acc6d42cd` (all results in §4).
- This report and the architecture update are committed on top of it (documentation only); the final
  pushed SHA is given in the PR description.

## 8. Remaining limitations

- **Cancel latency**: a cancel is noticed at the next lease renewal (up to 15 s by default).
- **Non-interruptible work delays cancellation**: a running backup finishes before the job becomes
  `cancelled`; the job page shows "stopping…" meanwhile. This is deliberate (no abandoned threads).
- **Backup orphans**: if the worker dies after a backup file is written but before its step is
  recorded, the next attempt writes a new backup; the earlier file stays in `backups/` (valid, not
  referenced, never deleted automatically).
- **ACL assessment is conservative**: it does not compute effective access, so a deny rule that
  actually blocks a broad allow still produces a warning.
- **Path races**: re-validation around creation narrows, but cannot fully close, a window in which a
  local process with write access to the parent folder swaps in a link (no handle-based creation).
  Ancestor folders with non-link reparse tags (for example cloud-file placeholders) are accepted;
  the root itself may not be any reparse point.
- **Redaction is pattern-based**: it recognises known credential shapes and (from M2) configured
  secret values; an arbitrary secret with no recognisable shape under an allowed field cannot be
  detected. Strict input models limit where such text can appear.
- **Real directory-symlink test** is skipped on this machine (no privilege); junction tests and a
  stubbed symlink test cover the logic.
- Unchanged from M1: interrupted jobs are recovered only by a running worker; right after a worker
  crash one API read can briefly hit a transient SQLite I/O error.
