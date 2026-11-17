from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.runtime.atomic import AtomicReplaceError
from src.runtime.process import ProcessSupervisor
from src.runtime.workspace import (
    CorruptWorkspaceError,
    IncompleteWorkspaceError,
    SecurityException,
    WorkspaceError,
    WorkspaceManager,
    _safe_remove_tree,
)


JOB_ID = "job_20261116_001"


def _manager(tmp_path: Path) -> WorkspaceManager:
    manager = WorkspaceManager(tmp_path / "data")
    manager.initialize()
    return manager


def test_job_and_deliverable_workspaces_are_separate(tmp_path):
    manager = _manager(tmp_path)
    job = manager.create_workspace(JOB_ID)
    deliverable_a = manager.create_workspace(JOB_ID, "deliverable_short_001")
    deliverable_b = manager.create_workspace(JOB_ID, "deliverable_long_001")
    other_job = manager.create_workspace("job_20261116_002")

    assert job.root == manager.workspaces_root / JOB_ID
    assert (job.root / "inputs").is_dir()
    assert (job.root / "logs").is_dir()
    assert deliverable_a.root == job.root / "deliverables" / "deliverable_short_001"
    assert deliverable_b.root != deliverable_a.root
    assert other_job.root != job.root
    deliverable_a.write_text("script.json", '{"format":"shorts"}')
    assert not (deliverable_b.root / "script.json").exists()


@pytest.mark.parametrize("bad", [
    "../escape.txt", r"..\escape.txt", "C:drive-relative.txt", r"C:\Windows\x",
    r"\\?\C:\x", r"\\server\share\x", "clip.mp4:ads", "CON", "nul.txt",
    "COM1.mp4", "trailing.", "trailing ", "folder//file.txt", "",
])
def test_artifact_paths_reject_windows_traversal_and_reserved_names(tmp_path, bad):
    workspace = _manager(tmp_path).create_workspace(JOB_ID)
    with pytest.raises(SecurityException):
        workspace.artifact_path(bad)


def test_workspace_rejects_symlink_escape_and_cleanup_never_follows_it(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("preserve", encoding="utf-8")
    link = workspace.root / "frames" / "escape"
    try:
        if os.name == "nt":
            completed = subprocess.run(
                [os.environ.get("COMSPEC", "cmd.exe"), "/c", "mklink", "/J", str(link), str(outside)],
                capture_output=True, text=True, shell=False, check=False,
            )
            if completed.returncode:
                pytest.skip(f"directory junction unavailable: {completed.stderr or completed.stdout}")
        else:
            link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory reparse point unavailable: {exc}")

    with pytest.raises(SecurityException):
        workspace.artifact_path("frames/escape/keep.txt")
    async def exercise():
        with pytest.raises(SecurityException):
            await manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=ProcessSupervisor())
    asyncio.run(exercise())
    assert sentinel.read_text(encoding="utf-8") == "preserve"


def test_concurrent_workspace_creation_is_serialized(tmp_path):
    manager = _manager(tmp_path)
    barrier = threading.Barrier(8)

    def create(_index):
        barrier.wait(timeout=5)
        return manager.create_workspace(JOB_ID)

    with ThreadPoolExecutor(max_workers=8) as pool:
        workspaces = list(pool.map(create, range(8)))
    manifests = [workspace._manifest() for workspace in workspaces]
    assert len({manifest["owner_token"] for manifest in manifests}) == 1
    assert all(workspace.root.is_dir() for workspace in workspaces)


def test_workspace_staged_artifact_is_verified_and_keeps_real_extension(tmp_path):
    workspace = _manager(tmp_path).create_workspace(JOB_ID)
    seen = []

    def validator(path: Path):
        seen.append((path.name, path.suffix, path.read_bytes()))

    target = workspace.write_bytes("master.mp4", b"synthetic media", validator=validator)
    assert target.read_bytes() == b"synthetic media"
    assert seen[0][1:] == (".mp4", b"synthetic media")
    assert not list(workspace.root.glob("master.tmp-*"))


def test_external_stage_uses_real_suffix_and_promotes_only_after_validation(tmp_path):
    workspace = _manager(tmp_path).create_workspace(JOB_ID)
    staged = workspace.stage_artifact("master.mp4")
    assert staged.suffix == ".mp4"
    assert ".tmp-" in staged.stem
    staged.write_bytes(b"synthetic render")
    validated = []

    def validator(path: Path):
        validated.append(path.read_bytes())

    target = workspace.commit_staged_artifact("master.mp4", staged, validator=validator)
    assert target.read_bytes() == b"synthetic render"
    assert validated == [b"synthetic render"]
    assert not staged.exists()


def test_locked_target_preserves_verified_staged_artifact(tmp_path, monkeypatch):
    import src.runtime.atomic as atomic

    workspace = _manager(tmp_path).create_workspace(JOB_ID)
    target = workspace.root / "master.mp4"
    monkeypatch.setattr(atomic.os, "replace", lambda *_args: (_ for _ in ()).throw(PermissionError("locked")))
    with pytest.raises(AtomicReplaceError) as error:
        workspace.write_bytes("master.mp4", b"verified bytes", replace_attempts=1)
    staged = error.value.temporary_path
    assert staged.exists() and staged.suffix == ".mp4"
    assert hashlib.sha256(staged.read_bytes()).hexdigest() == hashlib.sha256(b"verified bytes").hexdigest()
    assert not target.exists()


def test_windows_locked_target_sharing_failure_is_bounded(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows sharing-violation semantics")
    workspace = _manager(tmp_path).create_workspace(JOB_ID)
    target = workspace.root / "locked.mp4"
    target.write_bytes(b"old")
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(str(target), 0x80000000, 0x1 | 0x2, None, 3, 0x80, None)  # GENERIC_READ, no FILE_SHARE_DELETE
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        with pytest.raises(AtomicReplaceError):
            workspace.write_bytes("locked.mp4", b"new", replace_attempts=1)
    finally:
        kernel.CloseHandle(handle)
    assert target.read_bytes() == b"old"


def test_cleanup_deletes_only_owned_temps_and_preserves_checkpoint_outputs_and_logs(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    (workspace.root / "frames").mkdir(exist_ok=True)
    (workspace.root / "frames" / "frame0001.tmp-0123456789ab.png").write_bytes(b"frame")
    (workspace.root / "master.tmp-0123456789ab.mp4").write_bytes(b"partial")
    (workspace.root / "checkpoints" / "voice.json").write_text("checkpoint", encoding="utf-8")
    (workspace.root / "checkpoints" / "voice.tmp-0123456789ab.json").write_text("recovery stage", encoding="utf-8")
    (workspace.root / "superseded" / "old.json").write_text("history", encoding="utf-8")
    workspace.write_text("master.mp4", "final")
    (workspace.root / "logs" / "recent.log").write_text("recent", encoding="utf-8")
    old_log = workspace.root / "logs" / "old.log"
    old_log.write_text("old", encoding="utf-8")
    os.utime(old_log, (time.time() - 1000, time.time() - 1000))
    supervisor = ProcessSupervisor()
    result = asyncio.run(manager.cleanup_workspace(
        JOB_ID, job_state="FAILED", processes=supervisor, log_retention_seconds=10,
    ))
    assert not (workspace.root / "frames").exists() or not any((workspace.root / "frames").iterdir())
    assert not (workspace.root / "master.tmp-0123456789ab.mp4").exists()
    assert (workspace.root / "checkpoints" / "voice.json").exists()
    assert (workspace.root / "checkpoints" / "voice.tmp-0123456789ab.json").exists()
    assert (workspace.root / "superseded" / "old.json").exists()
    assert (workspace.root / "master.mp4").read_text(encoding="utf-8") == "final"
    assert (workspace.root / "logs" / "recent.log").exists()
    assert not old_log.exists()
    assert str(Path("checkpoints") / "voice.json") in result["preserved"]


def test_cleanup_preserves_logs_until_retention_is_explicit(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    log = workspace.root / "logs" / "old.log"
    log.write_text("diagnostic", encoding="utf-8")
    os.utime(log, (time.time() - 1000, time.time() - 1000))
    asyncio.run(manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=ProcessSupervisor()))
    assert log.read_text(encoding="utf-8") == "diagnostic"


def test_cleanup_rejects_active_state_and_paths_outside_owned_workspace(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(SecurityException):
        _safe_remove_tree(outside, workspace.root)
    with pytest.raises(WorkspaceError, match="non-terminal"):
        asyncio.run(manager.cleanup_workspace(JOB_ID, job_state="RENDERING", processes=ProcessSupervisor()))
    assert outside.exists()


def test_cleanup_refuses_while_child_process_is_active_then_succeeds_after_cancel(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)

    async def exercise():
        supervisor = ProcessSupervisor()
        task = asyncio.create_task(supervisor.run(
            Path(sys.executable), ["-c", "import time; time.sleep(30)"], cwd=workspace.root,
            workspace_root=workspace.root, log_path=workspace.root / "logs" / "child.log", timeout_seconds=60,
        ))
        deadline = time.monotonic() + 5
        while not supervisor._children and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert supervisor._children
        with pytest.raises(RuntimeError, match="managed child is active"):
            await manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=supervisor)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        result = await manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=supervisor)
        assert not supervisor._children
        await supervisor.close()
        return result

    asyncio.run(exercise())


def test_cleanup_refuses_if_prior_managed_child_termination_was_not_verified(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    supervisor = ProcessSupervisor()
    supervisor._workspace_cleanup_failures[123] = workspace.root
    with pytest.raises(RuntimeError, match="termination was not verified"):
        asyncio.run(manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=supervisor))


def test_interrupted_creation_is_detected_without_automatic_deletion(tmp_path, monkeypatch):
    import src.runtime.workspace as workspace_module

    manager = _manager(tmp_path)
    real_atomic_write_json = workspace_module.atomic_write_json

    def fail_control_manifest(path, value, **kwargs):
        if path.name == ".workspace.json":
            raise OSError("simulated interruption")
        return real_atomic_write_json(path, value, **kwargs)

    monkeypatch.setattr(workspace_module, "atomic_write_json", fail_control_manifest)
    with pytest.raises(OSError, match="simulated interruption"):
        manager.create_workspace(JOB_ID)
    partial = manager.workspaces_root / JOB_ID
    assert partial.exists() and not (partial / ".workspace.json").exists()
    with pytest.raises(IncompleteWorkspaceError):
        manager.create_workspace(JOB_ID)
    assert partial.exists()

    async def run_incomplete():
        supervisor = ProcessSupervisor()
        await supervisor.run(
            Path(sys.executable), ["-c", "pass"], cwd=partial, workspace_root=partial,
            log_path=partial / "logs" / "incomplete.log", timeout_seconds=5,
        )

    with pytest.raises(RuntimeError, match="manifest is missing"):
        asyncio.run(run_incomplete())


def test_missing_and_corrupt_artifacts_are_reported(tmp_path):
    workspace = _manager(tmp_path).create_workspace(JOB_ID)
    with pytest.raises(FileNotFoundError):
        workspace.read_bytes("missing.json")
    workspace.write_text("data.json", "not-json")
    with pytest.raises(ValueError):
        workspace.read_bytes("data.json", validator=lambda data: __import__("json").loads(data))
    marker = workspace.root / ".workspace.json"
    marker.write_text("{bad", encoding="utf-8")
    with pytest.raises(CorruptWorkspaceError):
        workspace.read_bytes("data.json")


def test_missing_workspace_layout_directory_is_not_silently_recreated(tmp_path):
    workspace = _manager(tmp_path).create_workspace(JOB_ID)
    missing = workspace.root / "inputs"
    missing.rmdir()
    with pytest.raises(IncompleteWorkspaceError, match="directory is missing"):
        workspace.read_bytes("master.mp4")
    assert not missing.exists()


def test_read_only_shared_hard_link_cleanup_preserves_source(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    source = manager.shared_root / "b_roll" / "clip.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"shared fixture")
    manager.protect_shared_asset("b_roll/clip.mp4")
    assert manager.shared_assets.read_bytes("b_roll/clip.mp4") == b"shared fixture"
    assert not hasattr(manager.shared_assets, "write_bytes")
    link = manager.link_shared_asset(workspace, "b_roll/clip.mp4", "render_public/clip.mp4")
    assert link.stat().st_ino == source.stat().st_ino

    asyncio.run(manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=ProcessSupervisor()))

    assert not link.exists()
    assert source.read_bytes() == b"shared fixture"
    if os.name == "nt":
        assert source.stat().st_file_attributes & 1


def test_link_shared_asset_rejects_writable_source_without_changing_it(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    source = manager.shared_root / "b_roll" / "writable.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"writable source")
    before_mode = source.stat().st_mode
    with pytest.raises(WorkspaceError, match="READONLY attribute"):
        manager.link_shared_asset(workspace, "b_roll/writable.mp4", "render_public/writable.mp4")
    assert source.read_bytes() == b"writable source"
    assert source.stat().st_mode == before_mode
    assert not (workspace.root / "render_public" / "writable.mp4").exists()


def test_cleanup_removes_only_canonical_ephemeral_directories(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    deliverable = manager.create_workspace(JOB_ID, "deliverable_short_001")
    canonical = [
        workspace.root / "frames",
        workspace.root / "render_public",
        deliverable.root / "frames",
        deliverable.root / "render_public",
    ]
    protected = [
        workspace.root / "inputs" / "frames",
        workspace.root / "inputs" / "render_public",
        deliverable.root / "inputs" / "frames",
        deliverable.root / "inputs" / "render_public",
        deliverable.root / "custom" / "frames",
    ]
    for directory in canonical + protected:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "sentinel.bin").write_bytes(b"preserve me")

    result = asyncio.run(manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=ProcessSupervisor()))

    assert all(not directory.exists() for directory in canonical)
    assert all((directory / "sentinel.bin").read_bytes() == b"preserve me" for directory in protected)
    assert {Path(item) for item in result["deleted"]} >= {
        Path("frames"), Path("render_public"),
        Path("deliverables/deliverable_short_001/frames"),
        Path("deliverables/deliverable_short_001/render_public"),
    }


def test_archive_marks_workspace_read_only_and_blocks_future_processes(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    deliverable = manager.create_workspace(JOB_ID, "deliverable_short_001")
    workspace.write_text("preview.mp4", "fixture")
    supervisor = ProcessSupervisor()
    result = asyncio.run(manager.archive_workspace(JOB_ID, job_state="FAILED", processes=supervisor))
    assert result["archive_state"] == "FAILED"
    assert workspace.read_text("preview.mp4") == "fixture"
    with pytest.raises(WorkspaceError, match="archived workspace"):
        workspace.write_text("new.txt", "blocked")
    with pytest.raises(WorkspaceError, match="archived workspace"):
        deliverable.write_text("new.txt", "blocked")
    async def run_child():
        restarted_supervisor = ProcessSupervisor()
        return await restarted_supervisor.run(
            Path(sys.executable), ["-c", "pass"], cwd=workspace.root, workspace_root=workspace.root,
            log_path=workspace.root / "logs" / "archived-child.log", timeout_seconds=5,
        )
    with pytest.raises(RuntimeError, match="archived workspace"):
        asyncio.run(run_child())


def test_published_archive_copies_and_checksums_each_deliverable_master(tmp_path):
    manager = _manager(tmp_path)
    short = manager.create_workspace(JOB_ID, "deliverable_short_001")
    longform = manager.create_workspace(JOB_ID, "deliverable_long_001")
    short.write_bytes("master.mp4", b"short synthetic master")
    longform.write_bytes("master.mp4", b"long synthetic master")
    supervisor = ProcessSupervisor()

    result = asyncio.run(manager.archive_workspace(JOB_ID, job_state="PUBLISHED", processes=supervisor))

    archive = manager.storage_root / "published" / JOB_ID
    short_archive = archive / "deliverable_short_001" / "master.mp4"
    long_archive = archive / "deliverable_long_001" / "master.mp4"
    assert short_archive.read_bytes() == b"short synthetic master"
    assert long_archive.read_bytes() == b"long synthetic master"
    manifest = __import__("json").loads((archive / "archive_manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["masters"]) == 2
    assert result["archive_state"] == "PUBLISHED"
    assert short.read_bytes("master.mp4") == b"short synthetic master"
    assert longform.read_bytes("master.mp4") == b"long synthetic master"


def test_published_archive_requires_final_master_and_leaves_workspace_active_on_failure(tmp_path):
    manager = _manager(tmp_path)
    workspace = manager.create_workspace(JOB_ID)
    with pytest.raises(WorkspaceError, match="requires at least one final master"):
        asyncio.run(manager.archive_workspace(JOB_ID, job_state="PUBLISHED", processes=ProcessSupervisor()))
    workspace.write_text("still-active.txt", "yes")


def test_cleanup_visits_deliverable_temp_and_ephemeral_directories(tmp_path):
    manager = _manager(tmp_path)
    deliverable = manager.create_workspace(JOB_ID, "deliverable_short_001")
    (deliverable.root / "frames" / "nested").mkdir(parents=True)
    (deliverable.root / "frames" / "nested" / "frame.png").write_bytes(b"frame")
    (deliverable.root / "voice.tmp-0123456789ab.mp3").write_bytes(b"staged")
    result = asyncio.run(manager.cleanup_workspace(JOB_ID, job_state="FAILED", processes=ProcessSupervisor()))
    assert not (deliverable.root / "frames" / "nested" / "frame.png").exists()
    assert not (deliverable.root / "voice.tmp-0123456789ab.mp3").exists()
    assert any("frames" in deleted for deleted in result["deleted"])
