from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from app.config import Settings
from app.storage.paths import FOLDERS, REPOSITORY_ROOT, DataLayout, PathOutsideDataRootError


def test_fresh_data_root_gets_the_standard_layout(layout):
    for name in FOLDERS:
        assert (layout.root / name).is_dir()
    assert layout.database_path == layout.root / "db" / "studio.sqlite"


def test_layout_is_idempotent(layout):
    marker = layout.folder("media") / "keep.bin"
    marker.write_bytes(b"x")
    layout.ensure()
    assert marker.read_bytes() == b"x"


def test_default_data_root_uses_localappdata(monkeypatch, tmp_path):
    monkeypatch.delenv("STUDIO_DATA_ROOT", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert Settings().data_root == tmp_path / "GTA6MediaStudio"


@pytest.mark.parametrize("value", ["relative/path", r"\\server\share\studio"])
def test_data_root_must_be_absolute_and_local(monkeypatch, value):
    monkeypatch.setenv("STUDIO_DATA_ROOT", value)
    with pytest.raises(ValueError):
        Settings()


def test_data_root_cannot_be_inside_the_repository():
    with pytest.raises(ValueError, match="repository"):
        DataLayout(REPOSITORY_ROOT / "data")


@pytest.mark.parametrize(
    "relative",
    ["../outside.txt", "media/../../outside.txt", "/etc/passwd", r"C:\Windows\win.ini", r"\\server\x", "", "a\x00b"],
)
def test_resolve_inside_refuses_escapes(layout, relative):
    with pytest.raises(PathOutsideDataRootError):
        layout.resolve_inside(relative)


def test_resolve_inside_accepts_nested_relative_paths(layout):
    assert layout.resolve_inside(r"projects\p1\work\a.txt") == layout.root / "projects" / "p1" / "work" / "a.txt"
    assert layout.resolve_inside("media/ab/cd.mp4") == layout.root / "media" / "ab" / "cd.mp4"


@pytest.mark.skipif(os.name != "nt", reason="directory junctions are Windows-only")
def test_resolve_inside_refuses_a_junction(layout, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    junction = layout.folder("projects") / "link"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], check=True, capture_output=True)
    with pytest.raises(PathOutsideDataRootError):
        layout.resolve_inside("projects/link/file.txt")
    assert Path(outside).is_dir()
