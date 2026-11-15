from __future__ import annotations

from pathlib import Path

from src.runtime.host import qualify_host, validate_data_root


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
