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
* **Backend** — Python 3.13, FastAPI, synchronous SQLAlchemy 2.0, Alembic.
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
* The data root holds the database, backups, logs and the session token. A
  data root the studio creates gets a private access list (current user,
  SYSTEM, Administrators) that its folders inherit; the default location under
  `%LOCALAPPDATA%` is already user-only. The studio never changes the access
  list of an existing folder: Settings → Diagnostics warns if `db`, `backups`,
  `logs` or `run` are readable by Everyone, Users or Authenticated Users. A
  custom `STUDIO_DATA_ROOT` should be a private folder, not a shared one.
* Child processes (FFmpeg, the dev servers) start inside a Windows Job Object
  atomically at creation, so none can outlive the process that started it.
* Long-running jobs run only in the worker. A job interrupted by a restart is
  resumed after its last verified step if it is idempotent and within its
  attempt limit, otherwise it fails with a visible reason. Uploads are never
  retried automatically (M1/M5).
* Every production job has a traceable status and redacted logs (M1).
* Assets record provenance and permission metadata; an asset whose rights are
  not cleared cannot be used in a final render or publication. Recorded
  metadata is evidence, not a grant of rights to Rockstar IP (M4).
* Publishing requires a recorded human approval of the exact render (M5).

## 4. Milestones

| # | Milestone | Status |
|---|---|---|
| M0 | Skeleton: layout, API + worker + SPA, SQLite baseline, local security, backup | done |
| M1 | Job queue, worker lifecycle, job logs, Dashboard v0 | in progress |
| M2 | AI Provider Manager, secrets, cost ledger | planned |
| M3 | Research Hub, Script Studio | planned |
| M4 | Asset library, Production Studio (FFmpeg, subtitles, handoff) | planned |
| M5 | Review & Publishing (YouTube) | planned |
| M6 | Analytics | planned |

## 5. Deferred / out of MVP

These are **not implemented** and must not be described as available:

* Full startup recovery sweep (former REC-11). Only the simple
  lease-expiry rule in §3 is in scope.
* Chapter-specific regeneration.
* Revision carry-forward and reuse of artifacts across revisions.
* Agent City visualization (Babylon.js, SSE event bus), Telegram review gate.
* Distributed infrastructure: Kubernetes, Celery, Redis.
* Google ADK and Make.com.
* Tauri desktop packaging.
