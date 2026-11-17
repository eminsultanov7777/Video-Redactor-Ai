# Windows host qualification record

Recorded: 2026-11-15 (local host, read-only inventory; runtime/process smoke
rechecks performed 2026-11-16). These are observations
from this machine, not recommended defaults or production guarantees.

## Measured host facts

| Item | Observation |
|---|---|
| OS | Microsoft Windows 11 Home, version 10.0.26200, build 26200 |
| CPU | 12th Gen Intel Core i7-12650H, 10 cores / 16 logical processors |
| Installed / currently free physical memory | 15.71 GiB / 2.11 GiB |
| Detected GPUs | Intel UHD Graphics; NVIDIA GeForce RTX 4060 Laptop GPU |
| C: filesystem / capacity / free | NTFS / 406.88 GiB / 31.90 GiB |
| Python selected for implementation | 3.13.14 at `C:\Users\User\AppData\Local\Programs\Python\Python313\python.exe` |
| Python on unqualified `python` command | 3.10.11 (unsupported by this project) |
| FFmpeg / ffprobe on PATH | Not found / not found |
| `DATA_ROOT` | Not provisioned or qualified |
| Local skills tree | Repository `skills/` exists; runtime placeholder check is implemented |
| Subtitle font and FFmpeg libass | Windows Segoe UI exists; FFmpeg/libass cannot be qualified until FFmpeg is installed |
| TTS / STT prerequisites | Provider/model selection and installed runtime prerequisites are not yet qualified |
| Windows child containment smoke | 5 opt-in driver-process tests passed on 2026-11-16; exact child and grandchild process handles/creation times were checked for Job Object close, driver termination, task timeout/cancellation, and direct-child exit cleanup |

## Configuration values and assumptions

The application intentionally has no numeric default for global minimum free
space, worker concurrency, heavy-media concurrency, recovery-attempt limit,
stage timeouts, or format disk reservations. Those values must be measured and
approved before being put in the runtime environment. The observed free space
is a point-in-time measurement, not a safe floor or a workload benchmark.

The machine has a local NTFS C: volume, but this does not establish that a chosen
`DATA_ROOT` is outside OneDrive, writable, sufficiently provisioned, or has
adequate free space after reservations. Runtime startup validates the selected
root and required tools. Long-form and Shorts dispatch are unavailable until
their respective profile limits are configured and all global host checks pass.

## Qualification status

**NOT QUALIFIED for media production.** Current blockers include missing
FFmpeg/ffprobe, unconfigured global and format limits, and unprovisioned
`DATA_ROOT`. Do not dispatch media jobs. The application scaffold can be
developed with synthetic/mock data only. No GTA VI rights or commercial
publishing permission is established by this host record.

The host report now captures the active Python version/executable, CPU,
logical processor count, physical memory, GPU inventory when PowerShell/CIM is
available, resolved DATA_ROOT volume/filesystem and free-space information,
available FFmpeg/ffprobe paths and probe/build results, and configured global
and format limits. TTS and STT are explicitly reported as unqualified until
their provider/model prerequisites are selected and measured.

## Repeatable checklist

1. Select and record a local fixed NTFS `DATA_ROOT` outside the repository,
   OneDrive, and network shares; confirm write access and the operator-approved
   free-space floor.
2. Select a supported Python runtime and record the exact executable/version.
3. Install FFmpeg and ffprobe from an approved source; record versions and
   confirm `--enable-libass` plus the selected subtitle fonts.
4. Record GPU/driver and TTS/STT provider/model prerequisites after selection.
5. Measure representative Shorts and Long-form scratch/output usage and stage
   durations before setting profile reservations/timeouts.
6. Run `src.host_qualification` and retain its JSON report with the measured
   values. Do not treat configured values as measured evidence.

## Incomplete workspace recovery

1. Treat a workspace as incomplete when its expected `.workspace.json` or
   `.deliverable.json` ownership manifest is missing/invalid, a required layout
   directory is absent, or creation stopped before the ownership manifest was
   committed. Use the application error and the job ID to locate it under
   `DATA_ROOT\storage\workspaces\`.
2. Do not delete it automatically. The files may include verified checkpoints,
   staged outputs needed for recovery, or evidence needed to diagnose an
   interrupted operation. Automatic cleanup cannot reliably infer which data
   is disposable.
3. Stop the application and confirm no managed child process is using the
   workspace. Inspect the manifest as UTF-8 JSON, then inventory the workspace
   and compare file sizes/checksums with task logs and known checkpoints. Do
   not follow symlinks or junctions; do not alter shared assets under
   `storage\shared\`.
4. A human operator decides whether to restore a valid backup/checkpoint,
   quarantine the workspace outside the active workspace tree for diagnosis,
   or remove that specific owned workspace after confirming it contains no
   needed checkpoint/recovery artifact. Never use a broad recursive deletion
   against `DATA_ROOT`; do not remove shared assets or protected checkpoints as
   part of workspace disposition. Record the decision and evidence.
