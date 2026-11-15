from __future__ import annotations

from pathlib import Path
import pytest
import os
import subprocess

from src.runtime.host import HostQualificationError, qualify_host, require_qualified_host, validate_data_root


def test_data_root_inside_onedrive_is_rejected(tmp_path):
    onedrive = tmp_path / "OneDrive"
    target = onedrive / "runtime"
    onedrive.mkdir()
    target.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        validate_data_root(target, repo, {"OneDrive": str(onedrive)})
    except ValueError as exc:
        assert "OneDrive" in str(exc)
    else:
        raise AssertionError("OneDrive DATA_ROOT was accepted")


def test_data_root_network_path_is_rejected(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        validate_data_root(Path(r"\\server\share\factory"), repo, {})
    except ValueError as exc:
        assert "network" in str(exc)
    else:
        raise AssertionError("network DATA_ROOT was accepted")


def test_data_root_inside_repository_is_rejected(tmp_path):
    repo = tmp_path / "repo"
    nested = repo / "runtime"
    nested.mkdir(parents=True)
    try:
        validate_data_root(nested, repo, {})
    except ValueError as exc:
        assert "repository" in str(exc)
    else:
        raise AssertionError("repository DATA_ROOT was accepted")


def test_data_root_volume_check_uses_resolved_junction_target_before_creation(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows junction validation")
    repository = tmp_path / "repo"
    repository.mkdir()
    target = tmp_path / "target-volume" / "factory"
    target.parent.mkdir()
    link = tmp_path / "data-junction"
    completed = subprocess.run(
        [os.environ.get("COMSPEC", "cmd.exe"), "/c", "mklink", "/J", str(link), str(target.parent)],
        capture_output=True, text=True, check=False, shell=False,
    )
    if completed.returncode != 0:
        pytest.skip(f"directory junctions unavailable: {completed.stderr or completed.stdout}")
    seen: list[Path] = []

    def reject_volume(resolved: Path) -> tuple[bool, str]:
        seen.append(resolved)
        return False, "simulated network volume"

    with pytest.raises(ValueError, match="simulated network volume"):
        validate_data_root(link / "factory", repository, {}, volume_check=reject_volume)
    assert seen == [target.resolve()]
    assert not target.exists()


def test_bad_volume_blocks_host_directory_creation(tmp_path, settings_factory, monkeypatch):
    import src.runtime.host as host

    repository = tmp_path / "repo"
    repository.mkdir()
    root = tmp_path / "unqualified-root"
    skills = tmp_path / "skills"
    skills.mkdir()
    settings = settings_factory(DATA_ROOT=str(root))
    monkeypatch.setattr(host, "_windows_volume_info", lambda _path: (False, "network volume"))
    report = qualify_host(settings, repository, skills, require_windows=True)
    assert not report.global_ready
    assert not root.exists()


def test_host_report_records_runtime_hardware_and_configured_limits(tmp_path, settings_factory):
    repository = tmp_path / "repo"
    repository.mkdir()
    skills = tmp_path / "skills"
    skills.mkdir()
    settings = settings_factory(DATA_ROOT=str(tmp_path / "data"))
    report = qualify_host(settings, repository, skills, require_windows=False)
    assert report.host_facts["python_version"]
    assert report.host_facts["python_executable"]
    assert report.host_facts["logical_processors"]
    assert report.configured_limits["worker_concurrency"] == 2


def test_unsupported_python_runtime_fails_host_qualification(tmp_path, settings_factory, monkeypatch):
    import src.runtime.host as host

    repository = tmp_path / "repo"
    repository.mkdir()
    skills = tmp_path / "skills"
    skills.mkdir()
    settings = settings_factory(DATA_ROOT=str(tmp_path / "data"))
    monkeypatch.setattr(host.sys, "version_info", (3, 14, 0, "final", 0))
    report = qualify_host(settings, repository, skills, require_windows=False)
    check = next(check for check in report.checks if check.name == "python_runtime")
    assert not check.passed
    with pytest.raises(HostQualificationError, match="python_runtime.*executable"):
        require_qualified_host(report)


def test_host_qualification_disables_bad_profile_independently(tmp_path, settings_factory):
    repo = tmp_path / "repo"
    repo.mkdir()
    root = tmp_path / "data"
    skills = tmp_path / "skills"
    skills.mkdir()
    exe = tmp_path / "stub.exe"
    exe.write_bytes(b"mock executable")
    settings = settings_factory(
        DATA_ROOT=str(root),
        FFMPEG_EXE=str(exe),
        FFPROBE_EXE=str(exe),
        SHORTS_STAGE_TIMEOUT_SECONDS="Infinity",
    )

    def probe(_exe: Path, args: list[str]) -> tuple[int, str]:
        if "-buildconf" in args:
            return 0, "--enable-libass"
        return 0, "ffmpeg version mocked"

    report = qualify_host(settings, repo, skills, tool_probe=probe, require_windows=False)
    assert report.global_ready
    assert report.profiles["shorts"]["dispatch_enabled"] is False
    assert report.profiles["longform"]["dispatch_enabled"] is True


def test_host_report_fails_when_tools_are_missing(tmp_path, settings_factory):
    skills = tmp_path / "skills"
    skills.mkdir()
    settings = settings_factory(DATA_ROOT=str(tmp_path / "data"))
    report = qualify_host(settings, tmp_path, skills, require_windows=False)
    assert not report.global_ready
    assert any(check.name == "ffmpeg_available" and not check.passed for check in report.checks)
