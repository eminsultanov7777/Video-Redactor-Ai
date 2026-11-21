# Agent Instructions — GTA VI Media Studio

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
[docs/DECISIONS.md](docs/DECISIONS.md) before changing code. Documents under
`docs/archive/` describe a superseded product and are not specifications.

## Rules

* One application, one backend (`backend/app`), one SQLite database. Do not add
  a second backend, database, queue broker or orchestration service.
* Do not implement anything listed in ARCHITECTURE §7 (deferred) without an
  accepted ADR.
* Secrets never go to the frontend, the database, logs, job payloads or test
  fixtures. Redact free-form text before it is stored.
* Never delete user media, assets or job outputs automatically.
* Long-running work belongs in the worker, not in API request handlers.
* Every behavior change comes with tests; run `scripts/check.ps1` before
  committing.
* Development tools (Codex, Claude Code, Gemini) assist with code and review;
  they are not runtime AI providers and their credentials are never used by
  the application.
