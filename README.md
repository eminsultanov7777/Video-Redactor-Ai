# GTA VI Media Studio

Local-first application for managing the GTA VI YouTube production workflow:
research, AI-assisted scripting, production, review, publishing and analytics,
for Shorts and Long-form videos.

Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
Decisions: [docs/DECISIONS.md](docs/DECISIONS.md).

Implemented so far: **M0** (API, worker, web shell, database, local security,
verified backups) and **M1** (background job queue, worker lifecycle with
restart handling and cancellation, job logs, Dashboard, job detail page).
Research, AI, production and publishing features are not implemented yet.

## Requirements

* Windows 10/11
* Python 3.13 and [uv](https://docs.astral.sh/uv/)
* Node.js 20+ and npm
* FFmpeg/FFprobe on `PATH` (needed from milestone M4; reported on the
  Diagnostics page)

## Development

```powershell
cd backend;  uv sync --locked --extra dev;  cd ..
cd frontend; npm ci;  cd ..
.\scripts\dev.ps1      # API on 127.0.0.1:8765, worker, Vite on 127.0.0.1:5173
.\scripts\check.ps1    # backend tests, type check, lint, frontend tests
```

Open http://127.0.0.1:5173 during development. `dev.ps1` creates the database
on first start and upgrades an older one after writing a verified backup. Stop
it with Ctrl+C or by closing its window; all its processes stop with it. Set
`$env:STUDIO_ENABLE_DEMO_JOBS = '1'` first to enable the demo job types.

To serve the built UI from the API alone: `cd frontend; npm run build`, then open http://127.0.0.1:8765.

Data is stored under `STUDIO_DATA_ROOT` (default `%LOCALAPPDATA%\GTA6MediaStudio`).
Back up the database from Settings → "Back up database now", or with:

```powershell
cd backend; uv run python -m app db backup
```
