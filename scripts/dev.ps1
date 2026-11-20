# Start the API, the worker and the Vite dev server for development.
#
# The work is done by the Python launcher (backend/app/dev.py). It first creates
# the database, or upgrades an older one after a verified backup, then starts
# each process inside one Windows Job Object atomically at process creation, so
# nothing can run outside the job. Ctrl+C or closing this window stops
# everything; if the launcher itself is killed, Windows terminates every
# process in the job.
#
# Usage:  .\scripts\dev.ps1            (API 127.0.0.1:8765, UI http://127.0.0.1:5173)
#         $env:STUDIO_DATA_ROOT = 'D:\StudioData'; .\scripts\dev.ps1
#         $env:STUDIO_ENABLE_DEMO_JOBS = '1'; .\scripts\dev.ps1   (adds the demo job type)
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $repo 'backend'

foreach ($tool in 'uv', 'node') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not on PATH" }
}

Push-Location $backend
try {
    uv run --frozen python -m app.dev
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
