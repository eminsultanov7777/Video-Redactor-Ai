# Start the API, the worker and the Vite dev server for development.
# Ctrl+C stops all three. Every started process is placed in a Windows Job
# Object with KILL_ON_JOB_CLOSE, so child processes (uv launchers, Python,
# Node) are terminated when this script exits, even if they ignore Ctrl+C.
#
# Usage:  .\scripts\dev.ps1            (API 127.0.0.1:8765, UI http://127.0.0.1:5173)
#         $env:STUDIO_DATA_ROOT = 'D:\StudioData'; .\scripts\dev.ps1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $repo 'backend'
$frontend = Join-Path $repo 'frontend'

if (-not ('Studio.DevJob' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

namespace Studio {
    public static class DevJob {
        [StructLayout(LayoutKind.Sequential)]
        struct BASIC_LIMIT {
            public long PerProcessUserTimeLimit; public long PerJobUserTimeLimit;
            public uint LimitFlags; public UIntPtr MinimumWorkingSetSize; public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit; public UIntPtr Affinity; public uint PriorityClass; public uint SchedulingClass;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct IO_COUNTERS {
            public ulong ReadOperationCount; public ulong WriteOperationCount; public ulong OtherOperationCount;
            public ulong ReadTransferCount; public ulong WriteTransferCount; public ulong OtherTransferCount;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct EXTENDED_LIMIT {
            public BASIC_LIMIT Basic; public IO_COUNTERS Io;
            public UIntPtr ProcessMemoryLimit; public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed; public UIntPtr PeakJobMemoryUsed;
        }
        [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr CreateJobObject(IntPtr a, string n);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetInformationJobObject(IntPtr j, int c, ref EXTENDED_LIMIT i, uint l);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
        [DllImport("kernel32.dll", SetLastError = true)] public static extern bool CloseHandle(IntPtr h);

        public static IntPtr Create() {
            IntPtr job = CreateJobObject(IntPtr.Zero, null);
            if (job == IntPtr.Zero) throw new System.ComponentModel.Win32Exception();
            EXTENDED_LIMIT info = new EXTENDED_LIMIT();
            info.Basic.LimitFlags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (!SetInformationJobObject(job, 9, ref info, (uint)Marshal.SizeOf(typeof(EXTENDED_LIMIT))))
                throw new System.ComponentModel.Win32Exception();
            return job;
        }
        public static void Assign(IntPtr job, IntPtr process) {
            if (!AssignProcessToJobObject(job, process)) throw new System.ComponentModel.Win32Exception();
        }
    }
}
'@
}

function Start-InJob([IntPtr]$Job, [string]$Name, [string]$File, [string[]]$Arguments, [string]$Directory) {
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -WorkingDirectory $Directory -NoNewWindow -PassThru
    [Studio.DevJob]::Assign($Job, $process.Handle)
    Write-Host "started $Name (pid $($process.Id))"
    return $process
}

foreach ($tool in 'uv', 'npm') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not on PATH" }
}
if (-not (Test-Path (Join-Path $frontend 'node_modules'))) {
    throw "frontend dependencies are missing: run 'npm ci' in $frontend"
}

$job = [Studio.DevJob]::Create()
$processes = @()
try {
    $processes += Start-InJob $job 'api' 'uv' @('run', '--frozen', 'python', '-m', 'app', 'serve') $backend
    $processes += Start-InJob $job 'worker' 'uv' @('run', '--frozen', 'python', '-m', 'app.worker') $backend
    $processes += Start-InJob $job 'vite' 'npm.cmd' @('run', 'dev') $frontend
    Write-Host ''
    Write-Host 'GTA VI Media Studio is starting: open http://127.0.0.1:5173  (Ctrl+C stops everything)'
    $reported = @{}
    while (($processes | Where-Object { -not $_.HasExited }).Count -gt 0) {
        foreach ($process in $processes) {
            if ($process.HasExited -and -not $reported.ContainsKey($process.Id)) {
                $reported[$process.Id] = $true
                Write-Warning "dev process pid $($process.Id) exited with code $($process.ExitCode); the others keep running"
            }
        }
        Start-Sleep -Milliseconds 500
    }
}
finally {
    # Give processes that received Ctrl+C a moment to stop cleanly, then close the job,
    # which terminates everything still running inside it.
    $deadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $deadline -and ($processes | Where-Object { -not $_.HasExited })) {
        Start-Sleep -Milliseconds 200
    }
    [void][Studio.DevJob]::CloseHandle($job)
    Write-Host 'dev processes stopped'
}
