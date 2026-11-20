# M1 Final Fix Report — PR #1

Response to the independent final verification of `20d1469d031284541d60307004dc75a80b1bf849`
(`docs/coordination/CODEX_FINAL_VERIFICATION.md` in the verification checkout; verdict **BLOCK**:
one new P1, one P2 test-harness race; all earlier findings verified as resolved).

Fix commit: **`e0823d6985e3abe49ae665f4f40b36d524b82d53`** on `feature/m1-jobs` (one logical commit:
code, tests and the architecture note). This report is committed on top of it. Normal push, no
rebase, no force push, `main` unchanged, PR #1 not merged.

## 1. P1 — failed first ACL application was skipped on the next start

**Root cause.** `DataLayout.ensure()` (`backend/app/storage/paths.py`) applied the private ACL only
when the root *did not exist before this call* (`if not existed: make_private(root)`). If
`make_private` raised after `mkdir`, the root stayed on disk; on the next start `existed` was true,
the ACL step was skipped, and the data folders (`db`, `backups`, `logs`, `run`, …) were created under
whatever the root inherited. A crash between `mkdir` and `make_private` had the same effect.

**Fix.** Privacy is now a startup invariant verified from the real access list on every call to
`ensure()`, before any data folder is created. Nothing is inferred from "existed before", and no
"initialised" marker is stored or trusted.

| Root state at start | Action |
|---|---|
| Does not exist | create, apply the protected private ACL (current user, SYSTEM, Administrators), read it back; must assess as private |
| Exists and **empty** | treated as an initialisation that did not finish: apply the protected private ACL again and verify — regardless of what the folder currently inherits |
| Exists with content, private | used unchanged (its ACL is never modified) |
| Exists with content, not private | refused |
| ACL cannot be read, has a rule that cannot be interpreted, or `make_private` fails | refused |
| After the folders exist: `db`, `backups`, `logs` or `run` not private | refused |

Refusal raises `DataRootNotPrivateError` (a subclass of the existing `UnsafeDataRootError`) with the
reasons and what to do: remove access for other accounts, or set `STUDIO_DATA_ROOT` to a new folder.
API, worker, CLI and dev launcher all call `ensure()` at startup, so they stop. The existing typed,
fail-closed ACL assessment (`assess_path`) is the verification; the path and reparse-point checks are
unchanged and still run before and after creating the root.

**Why it is safe across crashes and repeated starts.** The decision depends only on the folder's
current contents and its actual access list, both read at every start:

- Failure or crash *before or during* securing the root leaves an **empty** root. Every later start
  re-applies the private ACL and verifies it, or refuses if that keeps failing. A failed first setup
  can never turn into an accepted, unverified second start.
- Data folders are created only *after* the root verified private. So a root with content was either
  secured and verified earlier, or is a folder the user supplied — the latter is accepted only if
  verification shows it is private.
- If privacy cannot be established (unreadable ACL, unknown ACE type, NULL DACL, broad allow, failure
  to apply), startup refuses. No error is swallowed, and the policy is not weakened.

**Files:** `backend/app/storage/paths.py`, `backend/tests/test_storage_security.py`,
`backend/tests/test_acl.py`, `docs/ARCHITECTURE.md` (§3).

**Regression tests** (`backend/tests/test_storage_security.py`, Windows):

- `test_failed_first_acl_application_is_retried_never_skipped`: first `make_private` fails → `ensure()`
  raises, the root exists and is empty, nothing was created in it; the second `ensure()` calls
  `make_private` again, the root is protected-private, and the folders exist.
- `test_a_root_whose_acl_keeps_failing_is_refused_on_every_start`: three starts, three refusals, root
  stays empty.
- `test_crash_between_creating_and_securing_the_root_is_recovered`: empty root with an inherited
  Everyone grant → secured and verified.
- `test_acl_verification_failure_prevents_startup`: ACL "applied" but still broad → refused, nothing
  created.
- `test_an_unreadable_access_list_prevents_startup`, `test_an_access_rule_needing_review_prevents_startup`.
- `test_an_existing_root_with_content_and_broad_access_is_refused_unchanged`: refused, ACL unchanged,
  no `db` created.
- `test_an_existing_private_root_is_used_unchanged`,
  `test_an_existing_inherited_private_root_is_accepted_without_changes`.
- `test_a_new_root_is_always_initialised_private` (existing) still passes.
- Updated in `backend/tests/test_acl.py`: an existing root whose `db` folder grants Everyone is now
  refused at startup (ACLs unchanged), while Diagnostics still reports why.

## 2. P2 — smoke-test `state.json` publication race

**Root cause.** In `backend/tests/windows_job_smoke_driver.py` the contained child wrote `state.json`
with a plain `write_text`, while the driver treated the file's existence as completion and parsed it
immediately. A read during the write gave `JSONDecodeError`. The driver's own `ready.json`, polled by
`test_windows_job_smoke.py` the same way, had the same pattern.

**Fix (test-only; process supervision unchanged).** The child writes `state.json.tmp-<pid>` in the
same folder, flushes, fsyncs, closes it, and `os.replace`s it onto `state.json`. The driver publishes
`ready.json` with the existing `atomic_write_json` (same-directory staged file, fsync, `os.replace`).
Readers can only ever see a complete JSON document. The `*.flag` files are existence-only signals and
need no change. No new test: the fix is structural, and the five smoke tests passed in four
consecutive runs (three targeted runs plus the final one).

## 3. Commands and results

Run on the working tree of `e0823d6`. The only change after the runs was the `docs/ARCHITECTURE.md`
wording, which no test reads.

| Check | Command | Result |
|---|---|---|
| Targeted | `uv run --frozen --extra dev pytest -q -p no:cacheprovider tests/test_storage_security.py tests/test_acl.py tests/test_paths.py tests/test_diagnostics.py tests/test_api_security.py` | 77 passed, 1 skipped |
| Targeted smoke (×3) | `STUDIO_RUN_WINDOWS_SMOKE=1 uv run --frozen --extra dev pytest tests/test_windows_job_smoke.py -q -p no:cacheprovider` | 5 passed, 5 passed, 5 passed |
| Backend suite | `uv run --frozen --extra dev pytest -q -p no:cacheprovider` | **218 passed, 6 skipped**, 1 warning (Starlette deprecation), 82.2 s |
| Windows smoke | `$env:STUDIO_RUN_WINDOWS_SMOKE='1'; uv run --frozen --extra dev pytest tests/test_windows_job_smoke.py -q -p no:cacheprovider` | **5 passed** |
| Frontend tests | `npm test` | **11 passed** |
| Typecheck | `npm run typecheck` | passed |
| Lint | `npm run lint` | passed |
| Build | `npm run build` | passed |
| Audit | `npm audit` | **found 0 vulnerabilities** |

The 6 skipped backend tests are the 5 opt-in smoke tests (run separately above) and
`test_a_symbolic_link_data_root_is_rejected` (`WinError 1314`: this account cannot create directory
symbolic links). No frontend code changed in this fix. There were no schema changes; head is still
`0002`, and the suite includes the fresh-database parity and 0001-to-head upgrade tests.

## 4. Remaining limitations

- **Stricter on existing roots:** a data folder that already holds data and is readable by a broad
  group (or has a `db`/`backups`/`logs`/`run` folder that is) now stops startup instead of only showing
  a Diagnostics warning. This is intended: the user must restrict it or choose another folder; the
  studio never re-permissions a folder that holds data.
- **Empty folders are re-secured:** a pre-existing *empty* folder configured as the data root receives
  the protected private ACL, the same as a newly created one.
- **Inherited privacy is accepted:** a root with content whose inherited ACL is private (for example a
  hand-made folder in the user profile) is used as is; it is not converted to a protected ACL, so a
  later broad change to its parent would be caught at the next start, not prevented.
- The ACL assessment stays conservative (no effective-access computation); path re-validation narrows
  but cannot fully close a link-swap window; the real directory-symlink test cannot run without the
  symlink privilege; thread-backed work cannot be interrupted; redaction is pattern-based; one
  transient SQLite I/O error after a worker crash is possible. All are carried over unchanged from the
  remediation report.

## 5. Final SHA

- Fix: `e0823d6985e3abe49ae665f4f40b36d524b82d53`
- Pushed head of `feature/m1-jobs` (this report on top): stated in the PR and the delivery message.
