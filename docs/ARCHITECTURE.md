# GTA VI Media Studio — Architecture

GTA VI Media Studio is a local-first, single-user application for managing the
complete GTA VI YouTube production workflow (Shorts and Long-form). It is one
application with one backend and one SQLite database. It is not a distributed
system.

## 1. Process model

```
 Browser (React + TypeScript + Vite SPA)   same origin: http://127.0.0.1:<port>
        │  REST JSON, X-Studio-Token header, Host/Origin checked
        ▼
 ┌──────────── API process (FastAPI, one uvicorn process) ─────────────┐
 │ routers → services → db / ai gateway / storage                      │
 │ secrets stay in the backend; the SPA never receives them            │
 │ serves the built SPA at /                                           │
 └──────────────┬──────────────────────────────────────────────────────┘
                │ SQLite (WAL, busy_timeout, short BEGIN IMMEDIATE writes)
                ▼
         DATA_ROOT\db\studio.sqlite
                ▲
 ┌──────────────┴──── Worker process (python -m app.worker) ───────────┐
 │ long-running jobs: AI generation, transcription, probe, render,     │
 │ handoff export/import, upload, analytics                            │
 │ child processes (ffmpeg/ffprobe) run inside a Windows Job Object    │
 └──────────────┬──────────────────────────────────────────────────────┘
                ▼
 DATA_ROOT\ media\ projects\ exports\ backups\ logs\ models\ run\
```

* **Frontend** — React + TypeScript + Vite, React Router, TanStack Query.
  Types are generated from the backend OpenAPI schema.
* **Backend** — CPython 3.13.14, FastAPI, synchronous SQLAlchemy 2.0, Alembic.
* **Database** — one SQLite file. Startup refuses a schema that is not at the
  Alembic head.
* **Storage** — local filesystem under `DATA_ROOT`
  (default `%LOCALAPPDATA%\GTA6MediaStudio`). Nothing is deleted automatically.
* **Worker** — a separate Python process; the database is the job queue
  (milestone M1). No Celery/Redis.
* **Media** — FFmpeg and FFprobe (M4); subtitles with faster-whisper (M4).
* **AI** — provider adapters behind one gateway: Gemini and OpenRouter (M2),
  Ollama later. Fallback between providers is explicit, never silent.
* **Desktop packaging** — Tauri 2 is deferred until the web app proves useful.
* **External editors** — supported through file/project handoff (export folder,
  subtitles, EDL/FCPXML) and re-import of the edited render; editing is not
  recreated in the app.

## 2. Product modules

1. Dashboard
2. Research Hub
3. AI Provider Manager
4. Script Studio
5. Production Studio
6. Review & Publishing
7. Analytics
8. Settings and Integrations

## 3. Core rules

* API keys and OAuth tokens never reach the frontend, the database, logs or
  job payloads. They are stored in the OS credential store (M2).
* The API binds to `127.0.0.1` only. Every `/api` request except the session
  bootstrap requires the per-install `X-Studio-Token`; the Host header must be
  a loopback name and a present `Origin` must be an allowed local origin.
  There is no CORS.
* The data root holds the database, backups, logs and the session token. The
  configured path is checked as written, before it is resolved: no component
  may be a junction or symbolic link and the root itself may not be any
  reparse point. The check repeats right before and after the root is
  created. Privacy is a startup invariant checked from the real access list on
  every start, before any data folder is created: a new or still-empty root
  gets the protected private access list (current user, SYSTEM,
  Administrators), which is read back and must be private - so a failed or
  interrupted first setup is retried, never skipped; a root that already holds
  data is used only if it is private (its access list is never changed);
  otherwise, or if the access list cannot be read or interpreted, the studio
  refuses to start with an explanation. The sensitive folders must be private
  too. "Private" is an allowlist of SIDs, not a list of known broad groups:
  every allow rule (ordinary, object, conditional/callback, inherited,
  inherit-only) must grant access only to the current user's SID (read from
  the process token), SYSTEM or BUILTIN\Administrators; OWNER RIGHTS counts
  only when the folder's owner is one of those. Any other user, group or
  capability SID makes the folder not private. Deny rules never cancel an
  allow; a missing access list, an unrecognised rule, an unreadable
  descriptor or an unresolvable user SID is never private. Settings →
  Diagnostics shows the same assessment for `db`, `backups`, `logs` and `run`,
  naming each unapproved principal. A custom `STUDIO_DATA_ROOT` should be a
  new folder (the studio creates it privately) or one only you can access.
* Child processes (FFmpeg, the dev servers) start inside a Windows Job Object
  atomically at creation, so none can outlive the process that started it.
  Dev-launcher children get an explicit environment allowlist (Windows basics,
  plus `STUDIO_*` settings for Python or `STUDIO_API_URL` for Vite), never the
  launcher's whole environment.
* Long-running jobs run only in the worker. A job interrupted by a restart is
  resumed after its last verified step if it is idempotent and within its
  attempt limit, otherwise it fails with a visible reason. Uploads are never
  retried automatically (M1/M5).
* Every production job has a traceable status and redacted logs (M1).
* Assets record provenance and permission metadata; an asset whose rights are
  not cleared cannot be used in a final render or publication. Recorded
  metadata is evidence, not a grant of rights to Rockstar IP (M4).
* Publishing requires a recorded human approval of the exact render (M5).

## 4. Background jobs (M1)

The `jobs` table is the queue (ADR-003). Code: `backend/app/jobs/`.

```
queued ──claim──► running ──► succeeded | failed | cancelled
queued ──cancel──► cancelled
running ──lease expired──► interrupted ──► queued              (retry policy "resume", attempts left)
                                       └─► failed              ("fail", or no attempts left)
                                       └─► needs_verification  ("verify", e.g. uploads; never retried)
```

* **Claim.** One `BEGIN IMMEDIATE` transaction takes the highest-priority,
  oldest queued job of a type the worker has a free slot for (1 heavy slot for
  media/backups, 2 light slots by default), sets a 60 s lease and counts the
  attempt. Every status change is a compare-and-set on `status`/`version`.
* **Lease.** The worker renews the lease every 15 s until the handler has
  actually stopped, including while it finishes after a cancel request. If
  another worker or the restart rule took the job, the handler is stopped and
  records nothing. Only the lease holder can record an outcome.
* **Cancellation.** A cancel request is noticed on the next lease renewal (at
  most 15 s). Child processes are killed through their Job Object at once.
  Work running in a thread (for example a database backup) cannot be
  interrupted, so it is never abandoned: the job keeps its slot and lease,
  the operation runs to completion, its step is recorded truthfully, and only
  then does the job become `cancelled`. Worker shutdown likewise waits for such
  work and for the lease keeper, including a heartbeat already in flight, to
  stop, then hands the lease back so the restart rule picks the job up. No
  side effect of a job can happen after it is reported cancelled, and a retry
  cannot overlap it.
* **Restart rule.** On start and every 30 s, a running job whose lease expired
  is marked interrupted and then follows its retry policy (diagram above).
  This is the simple lease rule; a full recovery sweep is deferred (§7).
* **Steps.** Handlers split work into named steps. A step's output is written
  to a staged file, flushed, hashed and atomically promoted under
  `projects/<project or _jobs>/<job id>/steps/`. A resumed job skips a step
  whose output still matches its recorded SHA-256 and reruns it otherwise.
  An *artifact step* records an output stored elsewhere under the data root
  (the backup file): its path, SHA-256 and size are kept with the step, and
  on resume it is reused only if it exists, matches its hash and passes its
  own verification; a missing or damaged artifact is never accepted, the step
  runs again. Job files are never deleted automatically.
* **Inputs and results.** Every job type declares strict input and result
  models (unknown fields are rejected). Invalid input is refused when the job
  is created (422, naming fields, never values). A payload may not contain
  credentials anywhere: secret-named keys and credential-looking values,
  however deeply nested, are refused. Results are redacted recursively before
  they are stored, and payloads, results, errors and log lines are redacted
  again when the API returns them.
* **Logs.** Job log lines, errors and progress notes are redacted before they
  are stored, capped at 4 KB per line and 5,000 lines per job. The UI polls
  new lines with an `after` cursor.
* **Listing.** `GET /api/v1/jobs` returns newest first and pages with a
  composite `(created_at, id)` cursor (`next_cursor`), so jobs created in the
  same instant are never skipped or repeated.
* **Job types:** `system.backup` (user-startable); `ai.provider_test`, `ai.model_check` and, only with
  `STUDIO_ENABLE_CREDENTIAL_CLEANUP=1`, `ai.credential_cleanup` (M2, started by their own AI endpoints). With
  `STUDIO_ENABLE_DEMO_JOBS=1`: `demo.steps`, `demo.no_retry`, `demo.verify`.
* **Retry** by the user creates a new job linked by `retry_of`; history is
  never rewritten. `needs_verification` jobs cannot be retried.

## 5. AI gateway and credentials (M2)

Code: `backend/app/ai/`. Status: implemented and release-verified with mocked providers. The release is
blocked by the gates in `docs/roadmap/M2_RELEASE_CHECKLIST.md`.

* **Gateway.** Services and jobs call one `ModelGateway` (`gateway.py`). Each call is one ledgered attempt,
  with no retries, no failover and no model substitution.
  * Adapters: Google Gemini and OpenRouter, using direct `httpx` to fixed hosts, no redirects and
    `trust_env=False`.
  * OpenRouter always sends `{"allow_fallbacks": false, "require_parameters": true, "data_collection": "deny",
    "zdr": true}`. Router models are refused, and a response naming another model is rejected.
* **Models.** Curated catalog, registered with `availability = unknown`.
  * The explicit `ai.model_check` job (one metadata request, no generation) sets `available` or
    `unavailable` for Gemini models.
  * `available` means "listed by provider metadata": it is not proof of generation access, quota or tier.
  * OpenRouter availability cannot be verified without generation (Batch 8.3, evidence-gated), so OpenRouter
    models stay `unknown` and cannot generate.
* **Connection test.** The `ai.provider_test` job makes one metadata request per provider.
* **Ledger.** One `ai_usage` row per outbound attempt. Unknown tokens or cost are NULL, never zero. Costs
  use fixed-point integers and are summed per currency only.
* **API keys.** Keys are stored only in Windows Credential Manager, as Generic credentials named
  `GTA6MediaStudio:ai:v2:{namespace}:{provider}:{opaque}`.
  * SQLite stores only the opaque reference. There is no plaintext or other fallback.
  * Keys are write-only in the API, and replacement is staged (create → compare-and-set → delete old).
* **Credential ownership** (`ownership.py`, ADR-004). A credential store is built only when the per-user
  registry `HKCU\Software\GTA6MediaStudio\CredentialOwnership` maps this installation's namespace to this
  canonical data root.
  * Claims run under a per-user `Global\` mutex with a restrictive DACL and an owner check, and are verified
    by reading them back.
  * A copied data folder is `foreign` and locked. A custom folder with an unregistered namespace is
    `unconfirmed`. Damaged metadata is `invalid`.
  * Explicit, confirmed actions resolve each state: confirm original, register independent, transfer. No
    action deletes a credential.
  * Legacy v1 credentials are readable and removable only by the recorded legacy owner.
* **Credential inventory and cleanup.**
  * `GET /api/v1/ai/credentials` is read-only and returns counts only.
  * The destructive `ai.credential_cleanup` job is registered only when `STUDIO_ENABLE_CREDENTIAL_CLEANUP=1`
    is set. It is off by default until the cross-session lock verification passes. When enabled, it needs
    owned credentials and an explicit confirmation, and it deletes only old, unused credentials in this
    namespace.
* **UI.** The AI Provider Manager (`/providers`) has three tabs: providers and keys, models and default, usage
  and costs. It shows ownership notices, the stored-credentials panel, and the model-check and cleanup jobs
  through the shared jobs API.
* **Backups.** Backups and restores do not include Credential Manager keys. After restoring onto another
  computer or Windows account, enter the keys again. A restore into a different folder is treated as a copy.

## 5b. Projects (M3.0-A)

Code: `backend/app/projects/`, `backend/app/api/projects.py`, migrations `0005` and `0006`. Branch
`feature/m3-foundation`.

* `projects` holds the name, status (`active`/`archived`), origin (`user`/`legacy_unresolved`), optional default
  format and language, a `version` for optimistic concurrency, and timestamps. The immutable internal `id` is a
  UUID for new projects and preserves exact legacy attribution for placeholders. A separate canonical public
  UUID is used in API resource paths, responses and pagination cursors; the internal key is not exposed there.
* `jobs.project_id` and `ai_usage.project_id` are foreign keys to `projects` with `ON DELETE RESTRICT` (no
  cascade). NULL means unassigned/system work. Job folders stay `projects/<project_id or _jobs>/<job id>/`.
* API `/api/v1/projects`: create, list (cursor), detail (with job/usage counts), `PATCH` (rename, defaults;
  `expected_version`, `409` when stale or archived), `archive`, `unarchive`. There is no delete route.
* Migration 0005 gives every pre-existing non-NULL `project_id` a `legacy_unresolved` placeholder whose internal
  ID is that exact value. Migration 0006 adds a deterministic path-safe public UUID. Legacy job/usage attribution
  and job folders stay unchanged. Project routes, cursors, and job/AI usage `project_id` response fields expose
  only public UUIDs; stored foreign keys and folder attribution continue to use internal IDs.
* **Custom SQLite triggers on application tables are unsupported** (the application's own research
  triggers from migration 0007 are part of the schema). Both migrations refuse, before any change,
  when a trigger is attached to a table they rebuild.
* **Custom indexes on application tables are not guaranteed.**
  * Migration 0005 supports only plain, full indexes on `jobs` and `ai_usage`.
  * **Partial indexes and expression indexes on those tables are unsupported.** A read-only preflight
    refuses the migration before any change if one is found, or if index metadata cannot be read.
  * Supported indexes (plain and full UNIQUE) are compared by name, UNIQUE, key columns, sort order and
    collation before and after the rebuild, and any difference rolls the revision back. A custom index
    with COLLATE or DESC therefore stops the upgrade.
  * No SQL predicate or expression equivalence is claimed or computed.
  * Migration 0006 accepts only the primary key (`id`, ascending, BINARY collation) and the unmodified
    application index on `projects`.
  They refuse non-text attribution or pre-existing foreign key violations, verify data preservation, and run in
  one transaction with foreign keys off for table rebuilds and a full `foreign_key_check` before commit.
* Migration 0006 preserves the application-defined project index and refuses before changes if it finds any
  other project index or a dependent view, since those objects cannot be guaranteed through the SQLite rebuild.
* Not yet: archive does not block new jobs (no project-scoped job types exist yet), and there is no project UI.

## 5c. Research foundation (M3.0-B backend)

Code: `backend/app/research/` (`sources.py`, `packages.py`, `plans.py`, `common.py`), `backend/app/api/research.py`,
migration `0007`. Branch `feature/m3-0-b-backend`. Contract: `docs/roadmap/M3_0_B_API_CONTRACT.md`. No AI provider
is called.

* **Sources:** manual admission of URL, text or file sources with provenance, a category, a rights status and a
  terms note. Nothing is fetched (the feed allowlist is empty). Provenance is immutable; archive and unarchive
  are the only changes.
* **Snapshots:** append-only versions whose bytes are private create-only files under
  `DATA_ROOT/projects/<project>/research/sources/<source>/snapshots/`, with paths built from public UUIDs.
  * SHA-256 and size are computed by the backend. Every content read re-verifies them, and a mismatch or missing
    file is reported or refused, never repaired.
  * Rows and the file are written in one transaction, and the file is removed if the transaction fails.
  * Text types and PDF/PNG/JPEG are accepted, with magic-byte checks and size limits.
* **Research packages:** immutable versions with ordered claims (criticality and a human-set disposition) and
  evidence.
  * Evidence cites a same-project snapshot by its hash through a locator (`text_quote`, `char_range`, `page`,
    `section`) that is checked against the verified content.
  * Each version has a canonical `content_sha256`.
* **Content plans:** immutable versions built on one effectively approved package version.
* **Approvals:** append-only human decisions bound to `content_sha256`.
  * Review state (`draft`, `approved`, `rejected`, `stale`) is computed on read.
  * A newer snapshot of a cited source, or a newer package version, makes the package version stale. That
    makes dependent plan versions stale, which blocks approval and new plan versions.
  * Unresolved critical claims block package approval.
* **Immutability:** application-defined triggers from `0007` make snapshots, versions, claims, evidence,
  approvals, packages and plans immutable, forbid deleting sources, and freeze source provenance. Every
  foreign key is `RESTRICT`.
* **Not yet:** URL or feed fetching, extraction, AI agents, scripts, and the Research Hub UI (Codex owns the
  frontend).

## 6. Milestones

| # | Milestone | Status |
|---|---|---|
| M0 | Skeleton: layout, API + worker + SPA, SQLite baseline, local security, backup | done |
| M1 | Job queue, worker lifecycle, job logs, Dashboard v0 | done |
| M2 | AI Provider Manager, secrets, cost ledger | implemented on `feature/m2-ai-provider-gateway`; release blocked by open gates (see the M2 release checklist) |
| M3 | Research Hub, Script Studio | in progress: M3.0-A projects on `feature/m3-foundation`; M3.0-B research backend on `feature/m3-0-b-backend` |
| M4 | Asset library, Production Studio (FFmpeg, subtitles, handoff) | planned |
| M5 | Review & Publishing (YouTube) | planned |
| M6 | Analytics | planned |

## 7. Deferred / out of MVP

These are **not implemented** and must not be described as available:

* Full startup recovery sweep (former REC-11). Only the simple
  lease-expiry rule in §4 is in scope.
* Chapter-specific regeneration.
* Revision carry-forward and reuse of artifacts across revisions.
* Agent City visualization (Babylon.js, SSE event bus), Telegram review gate.
* Distributed infrastructure: Kubernetes, Celery, Redis.
* Google ADK and Make.com.
* Tauri desktop packaging.
