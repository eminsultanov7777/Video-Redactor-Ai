# M2 Release Checklist — AI Provider Gateway

**Branch:** `feature/m2-ai-provider-gateway`. **Audited HEAD:** `2cd339285d2a6c44c04c15102619a4f91ae37f61`.

**Status: CONDITIONAL INTERNAL USE ONLY. Full M2 release BLOCKED by G1.** M2 is not released, must not be
merged to `main` and must not be described as released until G1 is verified and recorded here.

| Release level | Status |
|---|---|
| Conditional internal use (development and testing) | **Permitted**, only under the restrictions in "Conditional internal use" below |
| Full M2 release (merge to `main`, general use) | **Blocked** by G1 |
| Credential cleanup | **Disabled** (`STUDIO_ENABLE_CREDENTIAL_CLEANUP=false`, the default); must not be enabled |

Verification date: 2026-11-21. Results below were produced on this branch (see the Batch 8 report).
"Opt-in" tests need `STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1` on Windows.

## Release gates (mandatory)

| ID | Gate | Status |
|---|---|---|
| G1 | **Cross-session ownership lock verified in two genuinely separate logon sessions of the same Windows user** (manual harness `backend/tests/manual/cross_session_ownership_harness.py`, `summarize` → PASS with two different session IDs; then `STUDIO_CROSS_SESSION_EVIDENCE=<folder>` makes `test_cross_session_evidence_from_the_manual_harness` pass) | **OPEN / NOT VERIFIED.** No valid two-session evidence exists. A Task Scheduler S4U experiment is **invalid** for G1: its probe ran in Session 0 (not an interactive logon session of the user) and the Local mutex control also timed out, so the run could not distinguish cross-session serialization from a broken setup. Same-session and separate-process tests pass; that is not cross-session evidence. Cross-session serialization has **not** been empirically proven. |
| G2 | Independent Codex audit of the ownership remediation, the P1 lock fix, the harness correction, Batch 8.6 and the DACL read-back remediation | **CLOSED.** The independent Codex final M2 audit and the focused follow-up review of the DACL remediation at `2cd3392` passed with findings; the original DACL P2 (an existing Global mutex's DACL was not validated) is resolved. The follow-up audit report was supplied by the architect and is not checked into this repository. |
| G3 | Batch 8.3 OpenRouter availability | **Accepted limitation, not a blocker:** no OpenRouter model check exists (evidence-gated); OpenRouter models stay `unknown` and cannot generate. Must be stated in release notes. |

## Conditional internal use (permitted while G1 is open)

M2 may be used internally for development and testing so that M3 work can proceed. This is not a release.

**Permitted:**

* One interactive Windows session, one application installation and one data root.
* The **default configuration**, in particular `STUDIO_ENABLE_CREDENTIAL_CLEANUP` unset (default `false`).
* Everything non-destructive: providers, keys, connection tests, model checks, default model, usage ledger,
  the read-only credential inventory, and credential ownership with all protections (Global per-user mutex
  with owner and DACL read-back, registry read-back verification, fail-closed states). Ownership
  protections are **not** disabled or weakened.

**Prohibited until G1 is verified:**

* Running more than one copy of the application (or its worker) against different data roots at the same
  time.
* Using the application, or performing any ownership operation (confirm original, register independent,
  transfer), from different Windows logon sessions — for example Fast User Switching, a second RDP session,
  `runas` or scheduled tasks — while another session uses it.
* Enabling credential cleanup (`STUDIO_ENABLE_CREDENTIAL_CLEANUP=1`).

**Cleanup stays disabled.** With the default, the destructive `ai.credential_cleanup` job is not
registered in the worker; `POST /api/v1/ai/credentials/cleanup` answers `409 credential cleanup is disabled
in this release`; the UI shows "Cleanup is disabled in this release" and offers no cleanup control. Covered
by `test_credential_cleanup_is_disabled_by_default`,
`test_ai_validation_errors_never_echo_input_and_secret_routes_are_not_cached` and the frontend test
"credential cleanup disabled in this release".

**Residual risk:** ownership changes are serialized by the Global per-user mutex across processes in one
session (verified); serialization across logon sessions is designed but **not verified**. The ownership
actions never delete credentials, so the expected worst case is a locked installation that needs a
confirmed ownership action, not data loss. The single-session restriction above avoids relying on the
unverified behaviour.

**Full M2 release** requires: G1 verified with valid two-session evidence recorded here, the evidence test
passing, and an independent review of that evidence. Cleanup may be considered for enabling only after
that, as a separate decision.

### M3 development while G1 is open

M3 development may proceed on a **separate branch** (not `main`, not this branch) under the conditional
internal use restrictions above. M3 code, tests and documentation must not silently depend on unverified
cross-session ownership behaviour: they must not assume that ownership operations from different Windows
sessions are serialized, must not run multiple installations or sessions concurrently in tests or
workflows, and must not enable credential cleanup. Any M3 feature that would need cross-session or
multi-installation credential use must state that dependency explicitly and stay blocked until G1 is
verified.

## Verification checklist

| # | Check | Command / test | Result |
|---|---|---|---|
| 1 | Full gate: backend tests, API contract freshness, type check, lint, frontend tests | `scripts/check.ps1` | pass at `2cd3392`: backend 838 passed, 21 skipped (opt-in Windows tests, one privileged symlink test); API contract current; type check and lint clean; frontend 58 passed |
| 2 | Production frontend build | `cd frontend; npm run build` | built; bundle scanned: no `AIza`, `sk-or-v1`, `GTA6MediaStudio:ai:v`, `localStorage`, `sessionStorage` |
| 3 | Migration: M1-era (0002) → head via `python -m app db upgrade`, verified backup, data kept, exact model parity, namespace created afterwards without a migration | `tests/test_m2_release.py::test_an_m1_era_database_upgrades_to_head_with_parity_and_then_runs_m2` | pass |
| 4 | Migration: 0001 → head, 0002 → head, 0003 → 0004 with backups | `test_db_baseline.py`, `test_ai_schema.py`, `test_ai_migration_0004.py` | pass |
| 5 | Migration downgrades: 0004 → 0003 refused with model-less rows, allowed without; head → 0002 → head keeps M1 data; head → base → head | `test_ai_migration_0004.py`, `test_m2_release.py::test_head_to_m1_and_back_keeps_m1_data`, `test_db_baseline.py::test_every_migration_downgrades_cleanly` | pass |
| 6 | Startup refuses a non-head schema | `test_db_baseline.py::test_startup_refuses_a_database_not_at_head` | pass |
| 7 | End-to-end mocked workflow: enable → key → provider test job → model check job → default → generation in the real JobRunner → 3 ledger rows with honest NULLs → usage summary per currency | `test_m2_release.py::test_end_to_end_mocked_workflow_with_secret_leak_scans` | pass |
| 8 | Secret-leak scans (key, prompt and answer canaries, credential target names, namespace) over API responses, OpenAPI, log records and log files; key/prompt/answer/target over SQLite file, WAL/SHM and a verified backup (UTF-8 and UTF-16LE) | same test | pass |
| 9 | Frontend leak surfaces: no browser storage, cookies or console output in application code; DOM/storage canary checks in UI tests | `frontend/src/test/noBrowserStorage.test.ts`, `ai.test.tsx`, `credentials.test.tsx` | pass |
| 10 | API contract: every `/api/v1/ai` operation in OpenAPI requires the token and a loopback Host/Origin; validation errors on AI routes omit input and are `no-store`; no generation or secret-returning route or field | `test_m2_release.py` (3 tests) | pass |
| 11 | OpenRouter privacy preferences pinned (`allow_fallbacks: false`, `require_parameters: true`, `data_collection: deny`, `zdr: true`) | `test_openrouter_adapter.py`, `test_model_check.py` | pass |
| 12 | Windows Credential Manager (real, throwaway namespaces and values): round trip, replace, delete, enumeration isolation | opt-in `test_windows_secret_store_integration.py` | pass (2) |
| 13 | Ownership registry (real HKCU temporary key, real Global mutex): records, wrong value types, mutex serialization, copy isolation, separate-process blocking, two-process race with one owner, mutex owner/DACL read-back accepting the application's mutex and rejecting pre-created mutexes with unexpected DACLs | opt-in `test_windows_ownership_integration.py` | pass (14 at `2cd3392`), 1 skipped (G1 evidence) |
| 14 | Job Object smoke tests | opt-in `STUDIO_RUN_WINDOWS_SMOKE=1` (`test_windows_job_smoke.py`) | not re-run for M2 (M1 component, unchanged) |
| 15 | Startup with no provider configured; worker starts without configuration | `test_gateway.py::test_worker_starts_without_provider_configuration` | pass |
| 16 | Cross-session ownership lock (G1) | manual harness | **OPEN / NOT VERIFIED** (S4U Session 0 experiment invalid) |
| 17 | UI checked in a real browser against a running API and worker | manual | **not done** (Vitest/jsdom only) |

## Operations notes

* Keys are in Windows Credential Manager, not in backups. After restoring a backup on another computer or
  Windows account, add the keys again. Restoring into a different data folder is treated as a copy:
  register it as an independent installation.
* A copied or moved data folder shows "AI credentials are locked" on the Providers tab; resolve it with
  the offered, confirmed action (register independent, confirm original, or transfer after a move).
* Never delete `HKCU\Software\GTA6MediaStudio\CredentialOwnership` by hand while an installation is in
  use; a custom-location installation would then need confirmation again.
* No live provider calls are made by the test suite. A live smoke test (Batch 8.9) is not part of M2.

## Known limitations to state in release notes

* OpenRouter models cannot be verified or used for generation (Batch 8.3, evidence-gated).
* `available` means listed by provider metadata; generation access, quota and tier are only known when a
  request is made.
* Model prices are not configured, so costs are unknown (NULL), never zero.
* Credential cleanup is disabled by default and must stay disabled (see "Conditional internal use").
* Cross-session ownership serialization is not verified (G1): use one interactive Windows session, one
  installation and one data root.
* Credentials of a namespace whose database is gone, and legacy credentials that are not this
  installation's key, are never removed automatically.
