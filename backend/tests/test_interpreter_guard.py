from __future__ import annotations

import subprocess
import sys

import pytest

from app.runtime import interpreter
from app.runtime.interpreter import unsupported_python_message


@pytest.mark.parametrize("version, supported", [((3, 10, 11), False), ((3, 13, 13), False),
                                                ((3, 13, 14), True), ((3, 13, 15), False),
                                                ((3, 14, 0), False)])
def test_interpreter_guard_requires_exact_pinned_patch(version, supported):
    message = unsupported_python_message(version)
    assert (message is None) is supported
    if not supported:
        assert "requires exactly CPython 3.13.14" in message
        assert f"{version[0]}.{version[1]}.{version[2]}" in message


def test_interpreter_guard_rejects_non_cpython_implementation(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(interpreter.sys, "implementation", SimpleNamespace(name="pypy"))
    assert "requires exactly CPython 3.13.14" in unsupported_python_message((3, 13, 14))


# Entry points must reject an unsupported interpreter before importing third-party packages.
ENTRYPOINTS: list[tuple[str, str]] = [("app.main", "fastapi"), ("app", "pydantic_settings"), ("app.worker", "sqlalchemy")]


@pytest.mark.parametrize("module, dependency", ENTRYPOINTS)
def test_entrypoint_rejects_unsupported_python_before_third_party_imports(module, dependency):
    code = f"""import importlib.abc, runpy, sys
sys.version_info = (3, 10, 11)
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == {dependency!r} or fullname.startswith({(dependency + '.')!r}):
            raise ModuleNotFoundError('blocked third-party dependency')
sys.meta_path.insert(0, Block())
runpy.run_module({module!r}, run_name='__main__')
"""
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 2
    assert "Unsupported Python runtime cpython 3.10.11" in completed.stderr
    assert "requires exactly CPython 3.13.14" in completed.stderr
    assert "ModuleNotFoundError" not in completed.stderr
