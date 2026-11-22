# Run every check that must pass before a commit:
# backend tests, OpenAPI/TypeScript contract freshness, type check, lint and frontend tests.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $repo 'backend'
$frontend = Join-Path $repo 'frontend'
$failures = @()

function Invoke-Step([string]$Name, [string]$Directory, [scriptblock]$Command) {
    Write-Host "==> $Name"
    Push-Location $Directory
    try {
        & $Command
        if ($LASTEXITCODE -ne 0) { $script:failures += $Name }
    }
    finally {
        Pop-Location
    }
}

Invoke-Step 'pinned Python runtime' $backend {
    uv run --frozen python -c "import sys; print(sys.version); raise SystemExit(sys.version_info[:3] != (3, 13, 14))"
}
Invoke-Step 'backend tests' $backend { uv run --frozen pytest -q -p no:cacheprovider }

Invoke-Step 'API contract is current' $frontend {
    Push-Location $backend
    try { uv run --frozen python -m app openapi --output openapi.json | Out-Null } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { return }
    $generated = Join-Path ([System.IO.Path]::GetTempPath()) "studio-schema-$PID.d.ts"
    npx openapi-typescript ../backend/openapi.json -o $generated | Out-Null
    if ($LASTEXITCODE -ne 0) { return }
    $current = (Get-Content (Join-Path $frontend 'src\api\schema.d.ts') -Raw) -replace "`r`n", "`n"
    $fresh = (Get-Content $generated -Raw) -replace "`r`n", "`n"
    Remove-Item $generated
    if ($current -ne $fresh) {
        Write-Host "frontend/src/api/schema.d.ts is stale: run 'npm run gen:api' after 'python -m app openapi'"
        $global:LASTEXITCODE = 1
    }
    else {
        $global:LASTEXITCODE = 0
    }
}

Invoke-Step 'frontend type check' $frontend { npx tsc -b --noEmit }
Invoke-Step 'frontend lint' $frontend { npx eslint . }
Invoke-Step 'frontend tests' $frontend { npx vitest run }

if ($failures.Count -gt 0) {
    Write-Host ''
    Write-Host "FAILED: $($failures -join ', ')"
    exit 1
}
Write-Host ''
Write-Host 'all checks passed'
