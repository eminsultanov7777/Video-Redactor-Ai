"""Standard-library-only Python runtime guard for application entry points."""

from __future__ import annotations

import sys


MINIMUM_PYTHON = (3, 13)
MAXIMUM_PYTHON_EXCLUSIVE = (3, 14)


def unsupported_python_message(version_info: object | None = None) -> str | None:
    """Return a diagnostic when the interpreter is outside the supported range."""
    detected = sys.version_info if version_info is None else version_info
    major, minor = detected[0], detected[1]  # type: ignore[index]
    if (major, minor) < MINIMUM_PYTHON or (major, minor) >= MAXIMUM_PYTHON_EXCLUSIVE:
        return f"Unsupported Python {major}.{minor}; GTA VI Media Studio requires >=3.13,<3.14."
    return None


def require_supported_python() -> None:
    message = unsupported_python_message()
    if message:
        print(message, file=sys.stderr)
        raise SystemExit(2)
