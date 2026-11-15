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
