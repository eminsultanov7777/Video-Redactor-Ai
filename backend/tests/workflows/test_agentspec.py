"""AgentSpec registry and canonical hash (M3.1 spec §6, §6.1; tests T-HASH-1, T-HASH-2)."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from app.workflows.agentspec import (
    FILE_ORDER, AgentSpecError, AgentSpecRegistry, compute_spec_hash, framed_bytes, load_spec,
)

REPO = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "agentspecs"
EXAMPLE = FIXTURES / "example" / "v1"
#: Committed test vector (T-HASH-1): sha256 of the §6.1 framing over the fixture's exact bytes.
EXAMPLE_SHA256 = "3b3a9a412687803de67b771fd223167570116714a94a6111943ca1a837ae677b"


@pytest.fixture
def spec_root(tmp_path) -> Path:
    root = tmp_path / "agents"
    shutil.copytree(FIXTURES, root)
    return root


def _version_dir(root: Path) -> Path:
    return root / "example" / "v1"


def _spec_json(directory: Path, **changes) -> None:
    data = json.loads((directory / "spec.json").read_text(encoding="utf-8"))
    data.update(changes)
    (directory / "spec.json").write_bytes((json.dumps(data) + "\n").encode("utf-8"))


# --------------------------------------------------------------------------- T-HASH-1

def test_the_committed_test_vector():
    assert compute_spec_hash(EXAMPLE) == EXAMPLE_SHA256


def test_the_framing_is_exactly_as_specified():
    files = {name: (EXAMPLE / name).read_bytes() for name in FILE_ORDER}
    expected = b"gta6-agentspec/1\n" + b"".join(
        name.encode("ascii") + b"\n" + str(len(files[name])).encode("ascii") + b"\n" + files[name] + b"\n"
        for name in ("spec.json", "system.md", "user.md.j2", "schema.py"))
    assert framed_bytes(files) == expected
    assert hashlib.sha256(expected).hexdigest() == EXAMPLE_SHA256


def test_the_fixture_bytes_are_lf_only_in_this_checkout():
    for name in FILE_ORDER:
        assert b"\r" not in (EXAMPLE / name).read_bytes(), f"{name} has CRLF: .gitattributes eol=lf is not applied"


def test_gitattributes_pins_lf_for_agentspecs():
    rules = (REPO / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "backend/app/workflows/agents/** text eol=lf" in rules
    assert "backend/tests/fixtures/agentspecs/** text eol=lf" in rules


# --------------------------------------------------------------------------- registry

def test_load_spec_reads_identity_limits_and_prompts():
    spec = load_spec(EXAMPLE)
    assert (spec.id, spec.version, spec.purpose, spec.output_schema) == ("example", 1, "example_stage", "example.v1")
    assert spec.max_input_bytes == 120000 and spec.required_capabilities == ("text_generation", "json_output")
    assert spec.ref == {"id": "example", "version": 1, "sha256": EXAMPLE_SHA256}
    assert spec.user_template == (EXAMPLE / "user.md.j2").read_text(encoding="utf-8")


def test_load_spec_hash_and_prompts_use_the_same_single_read_snapshot(spec_root, monkeypatch):
    directory = _version_dir(spec_root)
    system_path = directory / "system.md"
    original_read_bytes = Path.read_bytes
    reads = {}
    original_prompt = original_read_bytes(system_path)
    replacement = b"changed after the first read\n"

    def replace_after_read(path):
        data = original_read_bytes(path)
        if path.parent == directory:
            reads[path.name] = reads.get(path.name, 0) + 1
            if path == system_path:
                path.write_bytes(replacement)
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    spec = load_spec(directory)
    assert reads == {name: 1 for name in FILE_ORDER}
    assert spec.sha256 == EXAMPLE_SHA256
    assert spec.system_prompt == original_prompt.decode("utf-8")
    assert original_read_bytes(system_path) == replacement


def test_registry_resolves_exact_references_only(spec_root):
    registry = AgentSpecRegistry.load(spec_root)
    assert registry.resolve("example", 1, EXAMPLE_SHA256).sha256 == EXAMPLE_SHA256
    assert registry.latest("example").version == 1
    with pytest.raises(AgentSpecError) as caught:
        registry.resolve("example", 1, "0" * 64)
    assert caught.value.code == "hash_mismatch"
    with pytest.raises(AgentSpecError, match="no AgentSpec"):
        registry.get("example", 2)


def test_the_shipped_agents_root_loads():
    AgentSpecRegistry.load()  # README only for now; must not fail


# --------------------------------------------------------------------------- T-HASH-2: tamper, reorder, BOM, CRLF, unexpected

@pytest.mark.parametrize("name", FILE_ORDER)
def test_changing_any_single_byte_changes_the_hash(spec_root, name):
    directory = _version_dir(spec_root)
    data = bytearray((directory / name).read_bytes())
    data[0] = ord("X") if data[0] != ord("X") else ord("Y")
    (directory / name).write_bytes(bytes(data))
    try:
        assert compute_spec_hash(directory) != EXAMPLE_SHA256
    except AgentSpecError:
        pass  # e.g. spec.json no longer parses; also acceptable, never the old hash


def test_reordering_file_contents_changes_the_hash(spec_root):
    directory = _version_dir(spec_root)
    system, template = (directory / "system.md").read_bytes(), (directory / "user.md.j2").read_bytes()
    (directory / "system.md").write_bytes(template)
    (directory / "user.md.j2").write_bytes(system)
    assert compute_spec_hash(directory) != EXAMPLE_SHA256


def test_a_bom_is_refused_not_stripped(spec_root):
    directory = _version_dir(spec_root)
    (directory / "system.md").write_bytes(b"\xef\xbb\xbf" + (directory / "system.md").read_bytes())
    with pytest.raises(AgentSpecError) as caught:
        compute_spec_hash(directory)
    assert caught.value.code == "bom"


def test_crlf_is_refused_not_normalised(spec_root):
    directory = _version_dir(spec_root)
    (directory / "user.md.j2").write_bytes((directory / "user.md.j2").read_bytes().replace(b"\n", b"\r\n"))
    with pytest.raises(AgentSpecError) as caught:
        compute_spec_hash(directory)
    assert caught.value.code == "carriage_return"


@pytest.mark.parametrize("content", [b"no trailing newline", b"two trailing newlines\n\n", b"\n", b""])
def test_exactly_one_trailing_newline_is_required(spec_root, content):
    directory = _version_dir(spec_root)
    (directory / "schema.py").write_bytes(content)
    with pytest.raises(AgentSpecError) as caught:
        compute_spec_hash(directory)
    assert caught.value.code == "trailing_newline"


def test_invalid_utf8_is_refused(spec_root):
    directory = _version_dir(spec_root)
    (directory / "system.md").write_bytes(b"caf\xe9\n")
    with pytest.raises(AgentSpecError) as caught:
        compute_spec_hash(directory)
    assert caught.value.code == "not_utf8"


@pytest.mark.parametrize("extra", ["notes.txt", "schema.pyc", ".DS_Store", "spec.json.bak"])
def test_an_unexpected_file_fails_the_load(spec_root, extra):
    directory = _version_dir(spec_root)
    (directory / extra).write_bytes(b"x\n")
    with pytest.raises(AgentSpecError) as caught:
        AgentSpecRegistry.load(spec_root)
    assert caught.value.code == "unexpected_file"


def test_an_unexpected_directory_fails_but_pycache_is_tolerated(spec_root):
    directory = _version_dir(spec_root)
    (directory / "__pycache__").mkdir()
    (directory / "__pycache__" / "schema.cpython-313.pyc").write_bytes(b"\x00")
    assert AgentSpecRegistry.load(spec_root).get("example", 1).sha256 == EXAMPLE_SHA256  # never hashed
    (directory / "extra").mkdir()
    with pytest.raises(AgentSpecError) as caught:
        AgentSpecRegistry.load(spec_root)
    assert caught.value.code == "unexpected_file"


def test_a_missing_file_fails(spec_root):
    (_version_dir(spec_root) / "schema.py").unlink()
    with pytest.raises(AgentSpecError) as caught:
        AgentSpecRegistry.load(spec_root)
    assert caught.value.code == "missing_file"


@pytest.mark.parametrize(("changes", "code"), [
    ({"id": "other"}, "identity_mismatch"),
    ({"version": 2}, "identity_mismatch"),
    ({"unknown": 1}, "spec_json_invalid"),
    ({"purpose": "Bad Purpose"}, "spec_json_invalid"),
    ({"max_input_bytes": 200000}, "spec_json_invalid"),
    ({"max_output_tokens": 0}, "spec_json_invalid"),
    ({"timeout_seconds": 601}, "spec_json_invalid"),
    ({"temperature": "0.2"}, "spec_json_invalid"),
    ({"required_capabilities": ["text_generation", "text_generation"]}, "spec_json_invalid"),
    ({"required_capabilities": ["tools"]}, "spec_json_invalid"),
])
def test_spec_json_is_strict_and_matches_the_directory(spec_root, changes, code):
    directory = _version_dir(spec_root)
    _spec_json(directory, **changes)
    with pytest.raises(AgentSpecError) as caught:
        AgentSpecRegistry.load(spec_root)
    assert caught.value.code == code


def test_directory_names_are_strict(spec_root):
    (spec_root / "example" / "v1").rename(spec_root / "example" / "version1")
    with pytest.raises(AgentSpecError) as caught:
        AgentSpecRegistry.load(spec_root)
    assert caught.value.code == "unexpected_file"
    (spec_root / "example" / "version1").rename(spec_root / "example" / "v01")
    with pytest.raises(AgentSpecError):
        AgentSpecRegistry.load(spec_root)


def test_an_oversized_system_prompt_is_refused(spec_root):
    directory = _version_dir(spec_root)
    (directory / "system.md").write_bytes(("x" * 32_001 + "\n").encode("ascii"))
    with pytest.raises(AgentSpecError) as caught:
        AgentSpecRegistry.load(spec_root)
    assert caught.value.code == "system_prompt_too_long"
