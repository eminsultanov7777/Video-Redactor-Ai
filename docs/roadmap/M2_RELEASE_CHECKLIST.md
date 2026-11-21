# M2 Release Checklist — AI Provider Gateway

**Branch:** `feature/m2-ai-provider-gateway`. **Status: NOT RELEASED.** Release gates G1 and G2 are open
(see "Release gates"). M2 must not be merged to `main` or described as released until every gate below
is checked and independently audited.

Verification date: 2026-11-21. Results below were produced on this branch at the Batch 8.6 commit (see
the Batch 8 report). "Opt-in" tests need `STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1` on Windows.

## Release gates (mandatory)

| ID | Gate | Status |
|---|---|---|
| G1 | **Cross-session ownership lock verified in two genuinely separate logon sessions of the same Windows user** (manual harness `backend/tests/manual/cross_session_ownership_harness.py`, `summarize` → PASS with two different session IDs; then `STUDIO_CROSS_SESSION_EVIDENCE=<folder>` makes `test_cross_session_evidence_from_the_manual_harness` pass) | **OPEN** — no two-session evidence exists. Same-session process tests pass; that is not cross-session evidence. |
| G2 | Independent Codex audit of the ownership remediation, the P1 lock fix, the harness correction and Batch 8.6 | **OPEN** |
| G3 | Batch 8.3 OpenRouter availability | **Accepted limitation, not a blocker:** no OpenRouter model check exists (evidence-gated); OpenRouter models stay `unknown` and cannot generate. Must be stated in release notes. |

### Safe release option while G1 is open

If M2 must ship before G1 passes, ship with the **default configuration**:

* `STUDIO_ENABLE_CREDENTIAL_CLEANUP` unset (default `false`). The destructive `ai.credential_cleanup` job is
  then not even registered in the worker; `POST /api/v1/ai/credentials/cleanup` answers `409 credential
  cleanup is disabled in this release`; the UI shows "Cleanup is disabled in this release" and offers no
  cleanup control. Covered by `test_credential_cleanup_is_disabled_by_default`,
  `test_ai_validation_errors_never_echo_input_and_secret_routes_are_not_cached` and the frontend test
  "credential cleanup disabled in this release".
* Everything non-destructive stays available: providers, keys, connection tests, model checks, default
  model, usage ledger, the read-only credential inventory, and credential ownership with all protections
  (Global per-user mutex, owner check, read-back verification, fail-closed states). Ownership protections
  are **not** disabled or weakened by this option.
* Residual risk with cleanup disabled: two logon sessions registering ownership at the same instant are
  serialized by the Global mutex (verified across processes; cross-session not yet verified). The
  ownership actions never delete credentials, so the worst case is a locked installation, not data loss.
* Enable cleanup (`STUDIO_ENABLE_CREDENTIAL_CLEANUP=1`) only after G1 and G2 pass.

## Verification checklist

| # | Check | Command / test | Result |
|---|---|---|---|
| 1 | Full gate: backend tests, API contract freshness, type check, lint, frontend tests | `scripts/check.ps1` | pass: backend 775 passed, 14 skipped (opt-in Windows tests, one privileged symlink test); API contract current; type check and lint clean; frontend 58 passed |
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
| 13 | Ownership registry (real HKCU temporary key, real Global mutex): records, wrong value types, mutex serialization, copy isolation, separate-process blocking, two-process race with one owner | opt-in `test_windows_ownership_integration.py` | pass (5), 1 skipped (G1 evidence) |
| 14 | Job Object smoke tests | opt-in `STUDIO_RUN_WINDOWS_SMOKE=1` (`test_windows_job_smoke.py`) | not re-run for M2 (M1 component, unchanged) |
| 15 | Startup with no provider configured; worker starts without configuration | `test_gateway.py::test_worker_starts_without_provider_configuration` | pass |
| 16 | Cross-session ownership lock (G1) | manual harness | **OPEN** |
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
* Credential cleanup is disabled by default (see the safe release option).
* Credentials of a namespace whose database is gone, and legacy credentials that are not this
  installation's key, are never removed automatically.
