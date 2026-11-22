"""Standard-library-only Python runtime guard for application entry points."""

from __future__ import annotations

import sys


PINNED_PYTHON = (3, 13, 14)


def unsupported_python_message(version_info: object | None = None) -> str | None:
    """Return a diagnostic unless the exact extraction runtime is active."""
    detected = sys.version_info if version_info is None else version_info
    major, minor, micro = detected[0], detected[1], detected[2]  # type: ignore[index]
    implementation = getattr(sys.implementation, "name", "unknown")
    if implementation != "cpython" or (major, minor, micro) != PINNED_PYTHON:
        return (f"Unsupported Python runtime {implementation} {major}.{minor}.{micro}; GTA VI Media Studio requires "
                "exactly CPython 3.13.14.")
    return None


def require_supported_python() -> None:
    message = unsupported_python_message()
    if message:
        print(message, file=sys.stderr)
        raise SystemExit(2)
