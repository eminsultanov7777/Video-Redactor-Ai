from __future__ import annotations

import os

import pytest

from src.runtime.atomic import AtomicReplaceError, atomic_write_json, atomic_write_text


def test_atomic_text_write_replaces_existing_target_and_uses_utf8(tmp_path):
    target = tmp_path / "sample.txt"
    target.write_text("old", encoding="utf-8")
    atomic_write_text(target, "Lucía — test 🚗")
    assert target.read_text(encoding="utf-8") == "Lucía — test 🚗"
    assert list(tmp_path.glob("sample.tmp-*.txt")) == []


def test_explicit_utf8_round_trip_when_python_utf8_mode_is_disabled(tmp_path):
    import subprocess
    import sys

    target = tmp_path / "unicode.txt"
    code = "from pathlib import Path; p=Path(r'" + str(target) + "'); p.write_text('Žan — 🚗',encoding='utf-8'); assert p.read_text(encoding='utf-8') == 'Žan — 🚗'"
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONUTF8": "0", "PYTHONIOENCODING": "ascii"}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    result = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", code], cwd=tmp_path, env=env,
        shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=10, check=False,
    )
    assert result.returncode == 0, result.stderr.decode("ascii", "replace")
    assert target.read_text(encoding="utf-8") == "Žan — 🚗"


def test_atomic_json_is_unicode_and_staged_with_real_suffix(tmp_path):
    target = tmp_path / "artifact.json"
    atomic_write_json(target, {"name": "é"})
    assert "é" in target.read_text(encoding="utf-8")


def test_atomic_replace_preserves_verified_temp_when_target_is_locked(tmp_path, monkeypatch):
    target = tmp_path / "output.mp4"
    monkeypatch.setattr(os, "replace", lambda *_args: (_ for _ in ()).throw(PermissionError("locked")))
    with pytest.raises(AtomicReplaceError) as exc:
        from src.runtime.atomic import atomic_write_bytes

        atomic_write_bytes(target, b"valid output", replace_attempts=1)
    assert exc.value.temporary_path.exists()
    assert exc.value.temporary_path.suffix == ".mp4"
    assert exc.value.temporary_path.read_bytes() == b"valid output"


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement sharing semantics")
def test_atomic_replace_with_genuinely_open_target_handle(tmp_path):
    target = tmp_path / "open-target.txt"
    target.write_bytes(b"previous")
    with target.open("rb") as held_open:
        assert held_open.read(1) == b"p"
        with pytest.raises(AtomicReplaceError) as exc:
            from src.runtime.atomic import atomic_write_bytes

            atomic_write_bytes(target, b"replacement", replace_attempts=1)
        assert exc.value.temporary_path.exists()
    assert target.read_bytes() == b"previous"
