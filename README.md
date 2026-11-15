# GTA VI Content Factory

Windows-first application foundation for the Phase 1 implementation. This
milestone provides startup validation, host qualification, single-instance
protection, structured redacted logging, safe subprocess management, and
graceful runtime cleanup. It does not yet implement database-backed jobs or
production workers.

## Local setup

Use Python 3.11 or 3.12 (3.13 is supported by this environment's dependency
lock). From PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install uv
uv sync --locked --extra dev
```

Set the required host measurements before startup. No machine-specific values
are supplied as defaults:

```powershell
$env:DATA_ROOT = 'C:\GTA6CF'
$env:MIN_FREE_SPACE_BYTES = '<measured global floor in bytes>'
$env:MAX_RECOVERY_ATTEMPTS = '<reviewed positive integer>'
$env:WORKER_CONCURRENCY = '<qualified worker count>'
$env:HEAVY_MEDIA_CONCURRENCY = '<qualified heavy-media count>'
$env:SHORTS_STAGE_TIMEOUT_SECONDS = '<measured positive finite seconds>'
$env:SHORTS_DISK_RESERVATION_BYTES = '<measured positive bytes>'
$env:LONGFORM_STAGE_TIMEOUT_SECONDS = '<measured positive finite seconds>'
$env:LONGFORM_DISK_RESERVATION_BYTES = '<measured positive bytes>'
```

Alternatively, put the same keys in `%DATA_ROOT%\secrets\.env`. Keep secrets
out of the repository. Invalid or missing global values refuse startup;
invalid profile values disable dispatch for that profile. Do not copy the
placeholders above as literal values.

Run host qualification and start the scaffold:

```powershell
uv run python -X utf8 -m src.host_qualification --output host-report.json
uv run uvicorn src.main:app --host 127.0.0.1 --port 8000 --workers 1
```

The host report is an operator artifact; keep it outside version control if it
contains local paths. The app is scaffold-only and binds to loopback by default.

## Host qualification

See [HOST_QUALIFICATION.md](HOST_QUALIFICATION.md) for measured machine facts,
unmeasured assumptions, and unmet prerequisites. The host is not qualified for
media production until that record's blocking checks are resolved.
