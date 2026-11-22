"""Code-resident, versioned AgentSpecs and their canonical hash (M3.1 spec §6, §6.1).

Layout: ``<root>/<role>/v<N>/`` holding exactly four files, hashed in this order:

* ``spec.json`` — identity and limits (strict schema below).
* ``system.md`` — the system prompt (≤ ``MAX_MESSAGE_CHARACTERS``).
* ``user.md.j2`` — the task-message template; only ``{{ name }}`` placeholders (see :mod:`app.workflows.render`).
* ``schema.py`` — the output schema source. It is hashed here and imported by the stage code in a later batch.

File rules are checked on the exact bytes and are **never** normalised: UTF-8 without a BOM, LF only (no ``\\r``),
non-empty, exactly one trailing ``\\n``. Any other entry in a version directory fails the load. The single
exception is a ``__pycache__`` directory, which Python creates when ``schema.py`` is imported; it is never hashed.

Hash (spec §6.1)::

    sha256( b"gta6-agentspec/1\\n"
            + for name in FILE_ORDER: name + b"\\n" + str(len(data)) + b"\\n" + data + b"\\n" )
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ai.contracts import MAX_MESSAGE_CHARACTERS, MAX_OUTPUT_TOKENS, MAX_PROMPT_BYTES, MAX_TIMEOUT_SECONDS

FRAMING_HEADER = b"gta6-agentspec/1\n"
FILE_ORDER = ("spec.json", "system.md", "user.md.j2", "schema.py")
ALLOWED_GENERATED = frozenset({"__pycache__"})
ROOT_ALLOWED_FILES = frozenset({"README.md"})
CAPABILITIES = frozenset({"text_generation", "json_output"})
_ROLE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_VERSION_DIR = re.compile(r"^v([1-9][0-9]{0,5})$")
_BOM = b"\xef\xbb\xbf"
DEFAULT_ROOT = Path(__file__).resolve().parent / "agents"


class AgentSpecError(ValueError):
    """An AgentSpec directory or file violates the registry rules. ``code`` is stable for tests and logs."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _SpecJson(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=_ROLE.pattern)
    version: int = Field(ge=1, le=999_999)
    purpose: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")  # the gateway's UsageAttribution.purpose rule
    output_schema: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}\.v[1-9][0-9]{0,5}$")
    max_output_tokens: int = Field(ge=1, le=MAX_OUTPUT_TOKENS)
    temperature: float = Field(ge=0.0, le=2.0)
    timeout_seconds: float = Field(gt=0, le=MAX_TIMEOUT_SECONDS)
    max_input_bytes: int = Field(ge=1, le=MAX_PROMPT_BYTES)
    required_capabilities: list[str] = Field(min_length=1, max_length=len(CAPABILITIES))


@dataclass(frozen=True)
class AgentSpec:
    id: str
    version: int
    purpose: str
    output_schema: str
    max_output_tokens: int
    temperature: float
    timeout_seconds: float
    max_input_bytes: int
    required_capabilities: tuple[str, ...]
    sha256: str
    system_prompt: str
    user_template: str
    directory: Path

    @property
    def ref(self) -> dict[str, object]:
        """The ``AgentSpecRef`` a stage start must send back: ``{"id", "version", "sha256"}``."""
        return {"id": self.id, "version": self.version, "sha256": self.sha256}


def _check_file_bytes(name: str, data: bytes) -> str:
    if data.startswith(_BOM):
        raise AgentSpecError("bom", f"{name} starts with a UTF-8 byte order mark")
    if b"\r" in data:
        raise AgentSpecError("carriage_return", f"{name} contains a carriage return; only LF line endings are allowed")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise AgentSpecError("not_utf8", f"{name} is not valid UTF-8") from None
    if len(data) < 2 or not data.endswith(b"\n"):
        raise AgentSpecError("trailing_newline", f"{name} must be non-empty and end with exactly one newline")
    if data.endswith(b"\n\n"):
        raise AgentSpecError("trailing_newline", f"{name} must end with exactly one newline, not several")
    return text


def _version_directory_entries(directory: Path) -> None:
    names = {entry.name for entry in directory.iterdir()}
    unexpected = sorted(names - set(FILE_ORDER) - ALLOWED_GENERATED)
    if unexpected:
        raise AgentSpecError("unexpected_file", f"{directory} contains unexpected entries: {unexpected}")
    missing = [name for name in FILE_ORDER if name not in names]
    if missing:
        raise AgentSpecError("missing_file", f"{directory} is missing {missing}")
    for name in FILE_ORDER:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise AgentSpecError("not_a_file", f"{path} must be an ordinary file")
    for name in names & ALLOWED_GENERATED:
        if not (directory / name).is_dir() or (directory / name).is_symlink():
            raise AgentSpecError("unexpected_file", f"{directory / name} must be a directory")


def framed_bytes(files: dict[str, bytes]) -> bytes:
    """The exact hash input of §6.1 for the four files (already validated)."""
    parts = [FRAMING_HEADER]
    for name in FILE_ORDER:
        data = files[name]
        parts += [name.encode("ascii"), b"\n", str(len(data)).encode("ascii"), b"\n", data, b"\n"]
    return b"".join(parts)


def _read_validated_files(directory: Path) -> dict[str, bytes]:
    """Read and validate each AgentSpec file once; callers hash and decode this same snapshot of bytes."""
    _version_directory_entries(directory)
    files = {name: (directory / name).read_bytes() for name in FILE_ORDER}
    for name, data in files.items():
        _check_file_bytes(name, data)
    return files


def _hash_files(files: dict[str, bytes]) -> str:
    return hashlib.sha256(framed_bytes(files)).hexdigest()


def compute_spec_hash(directory: Path) -> str:
    """Validate the directory and file bytes, then hash them with the exact §6.1 framing (no normalisation)."""
    return _hash_files(_read_validated_files(directory))


def load_spec(directory: Path, *, role: str | None = None, version: int | None = None) -> AgentSpec:
    """Load one ``<role>/v<N>`` directory. ``role``/``version`` default to the directory names."""
    directory = Path(directory)
    if role is None:
        role = directory.parent.name
    if version is None:
        match = _VERSION_DIR.match(directory.name)
        if match is None:
            raise AgentSpecError("bad_version_dir", f"{directory.name!r} is not a v<N> directory")
        version = int(match.group(1))
    files = _read_validated_files(directory)
    sha256 = _hash_files(files)
    texts = {name: files[name].decode("utf-8") for name in FILE_ORDER}
    try:
        raw = json.loads(texts["spec.json"])
    except ValueError:
        raise AgentSpecError("spec_json_invalid", f"{directory}/spec.json is not valid JSON") from None
    if not isinstance(raw, dict):
        raise AgentSpecError("spec_json_invalid", f"{directory}/spec.json must be a JSON object")
    try:
        spec = _SpecJson.model_validate(raw)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in error["loc"]) or "spec" for error in exc.errors()})
        raise AgentSpecError("spec_json_invalid", f"{directory}/spec.json is invalid: {fields}") from None
    if spec.id != role:
        raise AgentSpecError("identity_mismatch", f"spec.json id {spec.id!r} does not match directory {role!r}")
    if spec.version != version:
        raise AgentSpecError("identity_mismatch", f"spec.json version {spec.version} does not match directory v{version}")
    capabilities = spec.required_capabilities
    if len(set(capabilities)) != len(capabilities) or not set(capabilities) <= CAPABILITIES:
        raise AgentSpecError("spec_json_invalid", f"{directory}/spec.json has unknown or duplicate capabilities")
    if len(texts["system.md"]) > MAX_MESSAGE_CHARACTERS:
        raise AgentSpecError("system_prompt_too_long",
                             f"system.md exceeds the gateway's {MAX_MESSAGE_CHARACTERS}-character message limit")
    return AgentSpec(
        id=spec.id, version=spec.version, purpose=spec.purpose, output_schema=spec.output_schema,
        max_output_tokens=spec.max_output_tokens, temperature=spec.temperature, timeout_seconds=spec.timeout_seconds,
        max_input_bytes=spec.max_input_bytes, required_capabilities=tuple(capabilities), sha256=sha256,
        system_prompt=texts["system.md"], user_template=texts["user.md.j2"], directory=directory,
    )


class AgentSpecRegistry:
    """All AgentSpecs under one root, loaded strictly at construction. Read-only at runtime."""

    def __init__(self, specs: dict[tuple[str, int], AgentSpec]) -> None:
        self._specs = dict(specs)

    @classmethod
    def load(cls, root: Path = DEFAULT_ROOT) -> AgentSpecRegistry:
        root = Path(root)
        if not root.is_dir():
            raise AgentSpecError("missing_root", f"AgentSpec root {root} does not exist")
        specs: dict[tuple[str, int], AgentSpec] = {}
        for role_dir in sorted(root.iterdir(), key=lambda p: p.name):
            if role_dir.is_file() and role_dir.name in ROOT_ALLOWED_FILES:
                continue
            if role_dir.name in ALLOWED_GENERATED and role_dir.is_dir():
                continue
            if role_dir.is_symlink() or not role_dir.is_dir() or not _ROLE.match(role_dir.name):
                raise AgentSpecError("unexpected_file", f"unexpected entry in the AgentSpec root: {role_dir.name!r}")
            for version_dir in sorted(role_dir.iterdir(), key=lambda p: p.name):
                match = _VERSION_DIR.match(version_dir.name)
                if version_dir.is_symlink() or not version_dir.is_dir() or match is None:
                    raise AgentSpecError("unexpected_file",
                                         f"unexpected entry in {role_dir.name}: {version_dir.name!r}")
                spec = load_spec(version_dir, role=role_dir.name, version=int(match.group(1)))
                specs[(spec.id, spec.version)] = spec
        return cls(specs)

    def all(self) -> list[AgentSpec]:
        return [self._specs[key] for key in sorted(self._specs)]

    def get(self, spec_id: str, version: int) -> AgentSpec:
        try:
            return self._specs[(spec_id, version)]
        except KeyError:
            raise AgentSpecError("unknown_spec", f"no AgentSpec {spec_id} v{version}") from None

    def latest(self, spec_id: str) -> AgentSpec:
        versions = [version for (identity, version) in self._specs if identity == spec_id]
        if not versions:
            raise AgentSpecError("unknown_spec", f"no AgentSpec {spec_id}")
        return self._specs[(spec_id, max(versions))]

    def resolve(self, spec_id: str, version: int, sha256: str) -> AgentSpec:
        """Exact match required: a stage start naming a stale hash is refused (§6)."""
        spec = self.get(spec_id, version)
        if spec.sha256 != sha256:
            raise AgentSpecError("hash_mismatch", f"AgentSpec {spec_id} v{version} hash does not match the request")
        return spec


@functools.cache
def default_registry() -> AgentSpecRegistry:
    """The application's code-resident AgentSpecs, loaded strictly once per process (read-only at runtime)."""
    return AgentSpecRegistry.load(DEFAULT_ROOT)


__all__ = ["AgentSpec", "AgentSpecError", "AgentSpecRegistry", "FILE_ORDER", "FRAMING_HEADER", "compute_spec_hash",
           "default_registry", "framed_bytes", "load_spec"]
