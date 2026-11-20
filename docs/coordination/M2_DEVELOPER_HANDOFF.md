# Developer Handoff — GTA VI Media Studio, M2 Batch 8 in progress

**Written:** 2026-11-21, against `feature/m2-ai-provider-gateway` at `e347cce`. **Updated:** 2026-11-21,
against `5be1dc1dcdc9d6133da3d584cd7f35fed109b4ab` (after Batch 8.4, its namespace hardening, Batch 8.5 and the canonical installation ownership remediation).
This file was not committed. Verify everything below against the repository before acting on it.

## 1. Purpose and vision

GTA VI Media Studio is a **local-first, single-user Windows application** for the full GTA VI YouTube workflow
(Shorts and long-form): research → AI-assisted scripting → production (FFmpeg, subtitles, editor handoff) →
human-approved review and publishing → analytics. Its eight modules are Dashboard, Research Hub, AI Provider
Manager, Script Studio, Production Studio, Review & Publishing, Analytics, and Settings & Integrations.

The long-term direction is in `docs/roadmap/M3_ARCHITECTURE_AND_PRODUCT_BLUEPRINT.md`. It is a proposal,
not built. It describes a human-directed, sequential workflow. Software "agent" roles run in the existing
worker and call the M2 gateway for every model request. Every model call goes through `ModelGateway`. There
is no direct provider SDK use, no Google ADK in the first M3, no silent paid routing, and publishing always
needs explicit human approval.

## 2. Architecture and key decisions (implemented)

Authoritative sources: `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md` (ADR-001..003).

* **Processes:** one FastAPI API process (`backend/app/main.py`), one worker process (`python -m app.worker`),
  and a React + TypeScript + Vite SPA (`frontend/`) served from the same loopback origin.
* **Database:** one SQLite database (WAL, short `BEGIN IMMEDIATE` writes, synchronous SQLAlchemy 2.0, Alembic).
  The schema head is **`0004`**. Startup refuses a schema that is not at head. `python -m app db upgrade` takes
  a verified backup first.
* **Job queue:** the database `jobs` table is the queue (M1 `JobRunner`, leases, cancellation, steps). Never
  add a second queue, worker, backend or database (`AGENTS.md`).
* **Local security:** loopback Host/Origin checks, an `X-Studio-Token` on every `/api` route, JSON-only writes
  (DELETE included), and no CORS. DATA_ROOT has fail-closed ACL and reparse-point checks.
* **AI layer** (`backend/app/ai/`):
  * `contracts.py`: strict models.
  * `errors.py`: a fixed `ProviderErrorCategory` taxonomy.
  * `secrets.py`: SecretStore.
  * `manager.py`: provider/model resolution, never substituting another model.
  * `gateway.py`: one ledgered attempt per call, no retries, no failover.
  * `ledger.py`: usage/cost ledger.
  * `pricing.py`: fixed-point nano-unit integers, never floats.
  * `adapters/gemini.py` and `adapters/openrouter.py`: direct `httpx`, fixed hosts, no redirects or retries,
    `trust_env=False`.
  * `catalog.py`: curated models with no prices.
  * `admin.py`: configuration service behind `backend/app/api/ai.py`.
  * `service.py`: shared API/worker composition through `create_ai_runtime(... adapters=default_adapters())`.
* **AI jobs** (`backend/app/jobs/ai_jobs.py`): `ai.provider_test` and `ai.model_check`. Both are light,
  `RetryPolicy.FAIL`, one attempt, and not user-startable through `/api/v1/jobs`. They are started only by
  their own AI endpoints.
* **Unknown is never zero:** missing token usage or cost is NULL, and currencies are never summed together.

## 3. Completed work (as committed)

| Milestone / batch | Commit(s) | State |
|---|---|---|
| M0 skeleton, M1 jobs/worker/dashboard | merged to `origin/main` via PR #1 (`48d503a`) | done |
| M2 spec | `bcae89e` | done |
| M2 B1 contracts · B2 Windows SecretStore · B3 schema (0003) · B4 gateway + ledger | `5a08f1b` · `73d7ba3` · `7053703` · `663718c` | done |
| M2 B5 Gemini adapter · OpenRouter adapter · OpenRouter privacy fix | `02f6c83` · `c0fa994` · `09d6b73` | done |
| M2 B6 management API, `ai.provider_test`, migration `0004` (model-less `provider_test` ledger rows) | `bd9d717` | done |
| M2 B7 frontend AI Provider Manager (`/providers`, `/providers/models`, `/providers/usage`) | `b543e5e` | done |
| M3 blueprint (docs only) | `6ae8fb5` | proposal |
| B8.1 provider-test cancellation race | `3b93260` | done |
| B8.2 Gemini model availability check (`ai.model_check`, `POST /api/v1/ai/models/check`) | `29effbe` | done |
| B8.2 audit remediation: metadata-only wording; only an explicit model-not-found 404 is `unavailable` | `a446f2f` | done |
| B8.2 terminology: `unavailable` means "not available for text generation", `reason` in the job result | `e347cce` | done |
| B8.2 result invariant: `ModelCheckResult` requires a `reason` (`not_found` or `no_text_generation`) when `unavailable` and none when `available`, matching `ModelAvailability` | `3c0f770` | done (Codex audit: PASS WITH FINDINGS) |
| B8.3 OpenRouter availability | `57a11b9` | **not implemented: investigation, two guard tests and docs only; no OpenRouter model check** |
| B8.2 hardening: `ModelCheckResult` frozen; JobRunner revalidates every handler result before storing | `1024d08` | done |
| B8.4 credential inventory (`GET /api/v1/ai/credentials`) and explicit `ai.credential_cleanup` job; malformed-result runtime test | `2ff07c2` | done; awaiting audit |
| B8.4 hardening: per-installation credential namespace; legacy v1 credentials read but never cleaned | `2b0f57b` | done; awaiting audit |
| B8.5 UI: model checks, stored-credentials panel, confirmed cleanup; `ModelOut.check_supported` | `f618d2e` | done; awaiting audit |
| B8.4 security: canonical installation ownership (HKCU registry, legacy v1 owner, copy/move/confirm actions, locked UI) | `5be1dc1` | done; awaiting audit |

Per-batch reports are in `docs/roadmap/M2_BATCH_*_IMPLEMENTATION_REPORT.md`. Batch 8 progress is in
`docs/roadmap/M2_BATCH_8_IMPLEMENTATION_REPORT.md`, and the plan is in `M2_BATCH_8_IMPLEMENTATION_PLAN.md`.

## 4. Git state (verified)

* The branch `feature/m2-ai-provider-gateway` is at HEAD `5be1dc1dcdc9d6133da3d584cd7f35fed109b4ab`, equal to
  `origin/feature/m2-ai-provider-gateway` (checked with `git ls-remote`).
* `origin/main` is `48d503a0c1c63ccdcc40ad2eb3ecdba047e32ec9`. **Local `main` is stale at `4ee06ae`.**
  Never commit to or merge into `main`. M2 is not merged and has no PR.
* Latest commits: `5be1dc1` ← `f618d2e` ← `2b0f57b` ← `2ff07c2` ← `1024d08` ← `3c0f770` ← `e347cce` ← `a446f2f` ← `57a11b9` ← `29effbe` ← `3b93260` ← `6ae8fb5` ← `b543e5e` ← `bd9d717`.
* **Untracked, never commit:**
  * the three `.patch` files (§11);
  * `docs/research/AI_PROVIDER_INTELLIGENCE_MATRIX.md` (provider research, not a configuration);
  * `docs/roadmap/CODEX_M2_BATCH_8_2_AUDIT.md` and `docs/roadmap/CODEX_M2_LATEST_REMEDIATION_AUDIT.md`
    (independent audits);
  * this handoff file.
* Other git worktrees exist (`GTA6-studio`, `GTA6-audit-m1`, `GTA6-db-core`, …). Do not delete or modify them.

## 5. Batch 8: remaining tasks and dependencies

From `M2_BATCH_8_IMPLEMENTATION_PLAN.md`. None of these are implemented.

| Sub-batch | Scope | Depends on | Class |
|---|---|---|---|
| 8.3 | OpenRouter model availability (see §6) | 8.2 infrastructure (done) | evidence-gated; no OpenRouter model check exists |
| 8.4 | Credential inventory + explicit `ai.credential_cleanup` job, with a per-installation namespace | none | **done** (`2ff07c2`, `2b0f57b`); awaiting audit |
| 8.5 | Frontend: model-check action, stored-credentials panel, confirmed cleanup, outcome wording | API contracts of 8.2–8.4 | **done** (`f618d2e`); awaiting audit |
| 8.6 | Release gate: full check plus build, migration up/down from M1-era databases, end-to-end mocked workflow, canary leak scans, opt-in Windows Credential Manager integration, `docs/ARCHITECTURE.md` M2 section and operations notes | 8.1–8.5 | release blocker |
| 8.7 / 8.8 / 8.9 | stale `started` ledger rows; a generation-backed model check; an opt-in live smoke test | product approval for 8.8 and 8.9 | optional / deferred |

**8.5 dependencies, reconciled with the plan:** `M2_BATCH_8_IMPLEMENTATION_PLAN.md` §3 makes 8.5 depend on
the API contracts of 8.2–8.4. In practice:

* 8.2 is done: `POST /api/v1/ai/models/check` and the `ai.model_check` job.
* 8.3 adds **no** API contract, because no OpenRouter model check is implemented. 8.5 handles OpenRouter
  through the existing `409` refusal and shows "cannot be verified without generation" (plan §8.5). If 8.3 is
  ever unblocked, its contract must be added to 8.5 then.
* 8.4 is done: `GET /api/v1/ai/credentials` and `POST /api/v1/ai/credentials/cleanup` (with
  `confirm: true`) back the stored-credentials panel. The model-check UI depends only on 8.2, plus
  `ModelOut.check_supported`.

The plan expects no new migration for Batch 8.

## 6. Batch 8.3: OpenRouter model availability

**Requirements** (from the user's 8.3 task):

* Use official docs only, and never use a generation prompt to test.
* Never infer availability from the provider connectivity test.
* Use the existing M1 job, with one ledger row per outbound attempt and NULL usage and cost.
* Keep the 8.1/8.2 cancellation and key-replacement guards.
* No automatic checks, retries, failover or paid generation.
* **If the docs cannot establish that a model is usable under our privacy restrictions, keep it `unknown`,
  do not weaken privacy, and document what is missing.**

**Current state:**

* `57a11b9` concluded that the docs do not establish this. Its findings are in §8.3 of the Batch 8 report.
* No per-endpoint data-collection field exists. `/api/v1/endpoints/zdr` is not documented as authoritative or
  account-specific. Account and guardrail Safety Retention settings are not exposed. `require_parameters`
  depends on each request. Status codes are undefined. Slug-to-`model_id` matching (including `:free`
  variants) is undocumented. Metadata billing is unstated.
* OpenRouter checks are refused with `409` before any credential read or request. `OpenRouterAdapter` has no
  `check_model`, and guard tests pin this.
* **8.3 has no implemented OpenRouter model-check capability.** It remains evidence-gated and open. Codex's
  audits count it as **not implemented**. The plan's and report's wording "resolved as a documented
  limitation" means only that the fallback path was taken, not that the batch is complete.
* Unblocking needs one of these: written confirmation from OpenRouter of the routing and ID rules, an approved
  opt-in live smoke test (8.9), or an approved generation-backed check with charge confirmation (8.8).
* Note that the research step made one unauthenticated public GET to `openrouter.ai/api/v1/endpoints/zdr`,
  with no key and no prompt.

## 7. OpenRouter privacy restrictions: never weaken

`backend/app/ai/adapters/openrouter.py` sends a copy of `PROVIDER_PREFERENCES` on every completion request:

```json
{"allow_fallbacks": false, "require_parameters": true, "data_collection": "deny", "zdr": true}
```

Also: no `models` fallback list, no `route`, `openrouter/*` routers refused, and a response naming a different
model rejected. Tests pin the constant (`test_privacy_preferences_constant_cannot_drift` and
`test_openrouter_privacy_preferences_are_unchanged_by_model_checks`). Any change needs explicit product
approval. A model that cannot be served under these settings must fail, never fall back.

## 8. API key and SecretStore rules

* Keys live only in **Windows Credential Manager** (`pywin32` `win32cred`, Generic credentials). New targets
  are `GTA6MediaStudio:ai:v2:{namespace}:{provider}:{uuid_hex}`. `namespace` is 32 hex characters, created
  once per installation in the `settings` table (`ai.credential_namespace`) and never replaced.
  * Legacy `GTA6MediaStudio:ai:v1:{provider}:{uuid_hex}` credentials are still read. They are removed only by an
    explicit key replacement or removal of the configured key, and are never deleted by cleanup.
  * The store enumerates only its own namespace plus legacy entries.
  * **Ownership:** a SecretStore is built only when `HKCU\Software\GTA6MediaStudio\CredentialOwnership` maps this namespace to this canonical data root (`app/ai/ownership.py`). A copy is `foreign`, an unregistered custom location is `unconfirmed`, and damaged metadata is `invalid`; credentials stay locked until an explicit, confirmed action resolves it. Legacy v1 read and delete need the recorded legacy owner. The test suite uses an in-memory registry (autouse fixture); opt-in Windows tests use a temporary HKCU key.
  * SQLite stores only the 32-character hex reference (`ai_providers.secret_ref`).
  * There is no plaintext, environment-variable or keyring fallback; an unavailable store fails closed (`503`).
* Keys never appear in API responses, SQLite, files, logs, job payloads, results or errors, the ledger, URLs,
  browser storage, React Query caches, console output, or test fixtures.
  * The frontend sends the key with a plain request (not a mutation), clears the input after every attempt,
    and never prefills it.
* `PUT /api/v1/ai/providers/{id}/key` is write-only with `no-store`. Validation errors on `/api/v1/ai/*` drop
  `input` and `ctx`.
  * Replacement is staged: new credential → compare-and-set activation → delete the old one (`SecretLifecycle`).
  * A key change clears the last test result and resets that provider's model availability to `unknown`.
* Only the worker reads credentials, inside a probe or generation. Provider errors are fixed categories raised
  `from None`.
* Development tools (Claude Code, Codex, Gemini) are not runtime providers, and their credentials are never used.

## 9. Testing

```powershell
.\scripts\check.ps1
```

`check.ps1` runs the backend pytest suite, checks that `frontend/src/api/schema.d.ts` matches the OpenAPI
export, then runs the frontend type check, ESLint and Vitest. Run it before every commit (an `AGENTS.md` rule).

```powershell
cd backend; uv run --frozen pytest -q -p no:cacheprovider tests/ai/test_model_check.py
```

```powershell
cd backend; uv run --frozen python -m app openapi --output openapi.json; cd ..\frontend; npm run gen:api
```

* Regenerate types after any API change.
* **Current verified baseline at `5be1dc1`** (full `scripts/check.ps1`, 2026-11-21, exit 0): backend
  **707 passed, 11 skipped**, API contract current, frontend type check and lint passed, **56** frontend tests
  passed (5 files).
  * Opt-in Windows tests (5: Credential Manager plus HKCU ownership) passed on this machine.
  * `f618d2e`: backend 683 passed, 8 skipped, 51 frontend tests passed.
  * The opt-in Windows Credential Manager integration test (2 tests, throwaway namespaces and values) passed on
    this machine.
* Historical baselines:
  * `3c0f770`: backend 618 passed, 7 skipped, 36 frontend tests passed.
  * `e347cce`: backend 610 passed, 7 skipped, API contract current, frontend type check and lint clean,
    36 frontend tests passed.
  * `a446f2f` (Codex remediation audit): backend 608 passed, 7 skipped, 35 frontend tests passed.
  * Skips: the opt-in Credential Manager test (`STUDIO_RUN_WINDOWS_CREDENTIAL_INTEGRATION=1`), the Job Object
    smoke tests (`STUDIO_RUN_WINDOWS_SMOKE=1`), and one symlink test that needs privileges.
* An autouse `no_real_network` fixture (`backend/tests/conftest.py`) makes any real `httpx` request fail. All
  provider tests use `httpx.MockTransport`. Never use real or paid keys.

## 10. Known audit findings and limitations

* **Open, from the Codex 8.2 audit (`CODEX_M2_BATCH_8_2_AUDIT.md`), still unresolved at `3c0f770`:**
  * **L1:** the Gemini name check accepts any `models/{code}-…` suffix, and `baseModelId` is not checked.
  * **L2:** a `succeeded` ledger row can sit on a cancelled job (intended, but not asserted by a test).
* **Superseded:** `CODEX_M2_LATEST_REMEDIATION_AUDIT.md` (audited `a446f2f`) is superseded for its medium
  status-vocabulary finding, which `e347cce` fixed (`unavailable` = "not available for text generation") and
  `3c0f770` completed (the result invariant). Keep the file as a historical record.
* **Codex note:** describe each commit's scope precisely (`57a11b9` also added tests).
* **Latest Codex audit (`3c0f770`):** PASS WITH FINDINGS. The implementation is correct. Its findings
  concerned documentation and handoff freshness, which this update addresses.
* **Semantics:**
  * `available` is metadata-confirmed only: no generation access, quota, tier or privacy guarantee.
  * `unavailable` means not available for text generation. The reason (`not_found` or `no_text_generation`) is
    only in the `ai.model_check` result and log, not stored.
  * A generic or ambiguous Gemini 404 is inconclusive. Whether Gemini ever returns `model_not_found` is undocumented.
* **Usable models:** only Gemini curated models can become `available`, so OpenRouter cannot generate in M2.
* **Docs gap:** `docs/ARCHITECTURE.md` still lists M2 as "planned" (fix in 8.6).
* **UI not checked in a browser:** the 8.5 UI is covered by Vitest and jsdom only. It has not been opened
  against a running API and worker.
* **Credential limitations:**
  * A copied data root shares its namespace.
  * Credentials of a deleted database's namespace, and legacy credentials that are not the configured key,
    remain until removed manually in Credential Manager.
  * The cleanup age window depends on the clock.
* **Ledger and billing:** a `started` ledger row stays after a failed terminal write (8.7). Billing of the
  `models.get` and `/key` metadata calls is undocumented.
* **Not verified live:** nothing was checked against live providers; live calls are not allowed.

## 11. Pre-existing patch files: preserve unchanged

These are untracked in the repository root. Never apply, edit, delete, stage or commit them.

| File | SHA-256 |
|---|---|
| `chapter-specific-doc.patch` | `4b0aa41e95c95b07d9dc7b50d7f23bb3e130edbf78bdf5d87cd36b5b4cb4f27e` |
| `db02-followup.patch` | `3cbc764d100a8da1e3e1f86aaffd19c761ce1b55e7003793126fcfc2879025b4` |
| `db02-reconciliation.patch` | `45cec54a1cf63b22df244e3cb1d1d965ea844ef35ecacc1a7bd7ad6b091702f3` |

## 12. Instructions for the next developer

1. **Check the starting state.** Run `git status`, confirm HEAD is `5be1dc1` (or report the difference),
   and check the `.patch` hashes.
2. **Read first.** `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, the M2 spec,
   `M2_BATCH_8_IMPLEMENTATION_PLAN.md`, `M2_BATCH_8_IMPLEMENTATION_REPORT.md`, and both `CODEX_*` audits.
3. **Work one sub-batch at a time,** only as the user assigns it. 8.3 needs new provider evidence or an approved
   alternative before any code change. 8.6 (release gate) is next. Stop after each sub-batch and wait for review.
4. **Respect the boundaries.**
   * Do not modify `main`, rewrite history, force-push, rebase, or delete branches or worktrees.
   * Stage files explicitly by name and never use `git add -A`, so untracked research, audit and patch files
     stay out of commits.
5. **Test before committing.** Every behaviour change comes with tests. Run the full `scripts/check.ps1` before
   committing and regenerate API types after contract changes.
6. **Report each sub-batch** in `M2_BATCH_8_IMPLEMENTATION_REPORT.md`: commit SHA, files, tests, security,
   limitations. Never claim M2 release completion before 8.6 passes.
7. **Stay in scope.** Make no live or paid provider calls, add no automatic retries, failover or background
   probes, and keep M3 work out of M2.
