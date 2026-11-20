# M2 Batch 7 — Frontend AI Management UI

**Branch:** `feature/m2-ai-provider-gateway` · **Starting commit:** `bd9d717071463371620e33e68cdf6ea80e392b7a`
· **Final commit:** the commit that adds this report (its SHA is given in the delivery message; a report
cannot contain its own hash). Frontend only: no backend file and no API contract was changed.

## Changed files

* New: `frontend/src/api/aiQueries.ts`, `frontend/src/pages/ai/AiSection.tsx`, `ProvidersPage.tsx`,
  `ModelsPage.tsx`, `UsagePage.tsx`, `format.ts`, `ai.test.tsx`; this report.
* Modified: `frontend/src/api/client.ts` (AI types from `schema.d.ts`, `apiPut`, `apiDelete`),
  `frontend/src/app/App.tsx` (routes), `frontend/src/pages/SettingsPage.tsx` (AI providers section),
  `frontend/src/pages/JobDetailPage.tsx` (no retry button for `ai.provider_test`),
  `frontend/src/styles.css`, `frontend/src/test/fakeApi.ts` (handlers can answer with an error status),
  `docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md` (status; Batch 8 carry-in).
* `schema.d.ts` was already current (the check script confirms "API contract is current").

## Pages and features

The existing "AI Provider Manager" navigation entry (previously a placeholder) now has three tabs:

* **Providers** (`/providers`): one card per registered provider with name, identifier, enabled state,
  key state ("Key configured"/"No key"), last test result and time ("Not tested" until a test has run —
  a key alone is never shown as healthy), safe error category labels, enable/disable, write-only key
  add/replace, key removal with an explicit confirmation step, and a connection test.
* **Connection test:** `POST /providers/{id}/test` → shows the job ID (link to the standard job page) and
  its status from the existing `useJob` polling (queued, running, succeeded, failed, cancelled; a timeout
  is a failed job whose safe error names `timeout`), the job's safe error text, and a "Cancel test" button
  using the existing cancel mutation. No automatic start or retry; after a result the button reads "Run a
  new test". The card states that the test checks the key with one metadata request and does not check
  model availability. The job page hides "Retry as a new job" for provider tests (the backend refuses it)
  and points to the provider page instead.
* **Models & default** (`/providers/models`): curated and registered models with provider, identifiers,
  availability exactly as returned, documented limits ("not documented" for null), informational
  free/paid tier and whether a price is configured. "Set as default" is enabled only when the backend
  would accept it (provider enabled, model registered and enabled); otherwise the reason is shown. The
  default card shows `usable` from the API and explains why an `unknown`-availability default is not usable.
* **Usage & costs** (`/providers/usage`): summary (optional From/Before dates) with one known-cost total per
  currency and a count of attempts with unknown cost; per provider/model rows with attempts, successes,
  known token sums and unknown-usage counts; records table with provider/model/outcome/purpose filters,
  keyset paging (Older/Newer using `next_cursor`) and links to jobs. Null tokens and costs display as
  "unknown"; a real 0 displays as 0. Costs are formatted from integer nano-units with `BigInt` (no
  floating point); currencies are never combined.
* **Settings:** an "AI providers" section shows enabled/key state per provider and links to the manager.

## API endpoints used

`GET /api/v1/ai/providers`, `PUT /api/v1/ai/providers/{id}`, `PUT` and `DELETE /api/v1/ai/providers/{id}/key`,
`POST /api/v1/ai/providers/{id}/test`, `GET /api/v1/ai/models`, `GET`/`PUT /api/v1/ai/default-model`,
`GET /api/v1/ai/usage`, `GET /api/v1/ai/usage/summary`, and the existing `GET /api/v1/jobs/{id}`,
`GET /api/v1/jobs/{id}/logs`, `POST /api/v1/jobs/{id}/cancel`. All calls go through `api/client.ts` (studio
token, JSON writes; `DELETE` sends `{}` because the backend requires JSON for every write).

## Security considerations

* The key exists only in the password input's component state; it is sent with a plain request
  (`saveProviderKey`), not a React Query mutation, so it is never kept as cached mutation variables. The
  input is cleared after every attempt, successful or not, never prefilled, `autocomplete="new-password"`.
* No browser storage is used; no key in URLs, query keys, notifications or console output. A failure message
  that contained the submitted key would be replaced with a generic one (tested).
* Secret references are not returned by the API and are not displayed. Only safe error categories/fixed
  messages from the backend are shown. Local auth, Host/Origin handling and CORS are unchanged.

## Tests and checks

* `npx vitest run`: **34 passed** (4 files; 22 new tests in `src/pages/ai/ai.test.tsx` covering provider
  rendering, enable/disable, key create/replace, input clearing, no key leakage in DOM/storage/console/URLs
  and error messages, removal confirmation, test-job creation and succeeded/failed/cancelled/refused states,
  no automatic retry, job-page retry hiding, catalog rendering, unknown availability, default selection
  restrictions and refusal, usage paging and filters, currency-separated totals, null vs zero, exact
  fixed-point formatting, empty and error states, Settings section).
* `npx tsc -b --noEmit`: passed. `npx eslint .`: passed. `vite build`: passed.
* Full `scripts/check.ps1`: **all checks passed** — backend 553 passed, 7 skipped (opt-in Windows
  integration/smoke tests and a symlink test needing extra privileges); API contract current; frontend type
  check, lint and tests passed.
* The UI was not checked by hand in a running browser; coverage is the component tests above.

## Known limitations

* **No model can be confirmed available.** Models stay `unknown` after enabling a provider and after a
  connection test; the backend has no availability check, so a selected default is shown as not usable.
  A future task needs an approved availability operation.
* The usage purpose filter offers only `provider_test` (the one purpose the frontend knows exists).
* Carried to Batch 8 (independent Batch 6 audit, medium): cancellation race in
  `backend/app/jobs/ai_jobs.py` — the provider's last-test status may be written after the probe returns but
  before cancellation is checked. Not changed in this batch, as instructed.
* Full `scripts/check.ps1` and the schema freshness check remain required again before the M2 release.

## Confirmations

* No real or paid provider calls: frontend tests use a stubbed `fetch`; backend tests use mocked transports.
* The three pre-existing untracked files `chapter-specific-doc.patch`, `db02-followup.patch` and
  `db02-reconciliation.patch` were preserved unchanged (SHA-256 verified before and after).
* `main` was not modified.
