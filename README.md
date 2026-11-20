# GTA VI Media Studio

Local-first application for managing the GTA VI YouTube production workflow:
research, AI-assisted scripting, production, review, publishing and analytics,
for Shorts and Long-form videos.

Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
Decisions: [docs/DECISIONS.md](docs/DECISIONS.md).

Current milestone: **M0 — skeleton** (API, worker, web shell, database
baseline, local security). No production features are implemented yet.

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

Open http://127.0.0.1:5173 during development. To serve the built UI from the
API alone: `cd frontend; npm run build`, then open http://127.0.0.1:8765.

Data is stored under `DATA_ROOT` (default `%LOCALAPPDATA%\GTA6MediaStudio`).
Back up the database with:

```powershell
cd backend; uv run python -m app db backup
```
