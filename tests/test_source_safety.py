from __future__ import annotations

import ast
from pathlib import Path


SOURCE_ROOT = Path(__file__).parents[1] / "src"
SUBPROCESS_NAMES = {"Popen", "run", "call", "check_call", "check_output"}


def _unsafe_calls(source: str, filename: str = "<fixture>") -> list[str]:
    violations: list[str] = []
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if any(keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
               for keyword in node.keywords):
            violations.append(f"{filename}: shell=True")
        if isinstance(node.func, ast.Attribute):
            method = node.func.attr
            owner = node.func.value.id if isinstance(node.func.value, ast.Name) else None
            if (owner, method) in {("os", "rename"), ("os", "remove"), ("os", "system"),
                                   ("shutil", "rmtree")}:
                violations.append(f"{filename}: {owner}.{method}")
            path_receiver = (owner == "Path" or
                             isinstance(node.func.value, ast.Call) and isinstance(node.func.value.func, ast.Name)
                             and node.func.value.func.id == "Path")
            if path_receiver and method == "rename":
                violations.append(f"{filename}: Path.rename")
            if owner == "subprocess" and method in SUBPROCESS_NAMES and node.args:
                for item in ast.walk(node.args[0]):
                    if isinstance(item, ast.Constant) and isinstance(item.value, str):
                        if item.value.lower().endswith((".cmd", ".bat")):
                            violations.append(f"{filename}: shim execution path {item.value}")
    return violations


def test_application_source_has_no_prohibited_execution_or_nonatomic_replace_patterns():
    violations: list[str] = []
    for path in SOURCE_ROOT.rglob("*.py"):
        violations.extend(_unsafe_calls(path.read_text(encoding="utf-8"), str(path)))
    assert not violations, "\n".join(violations)


def test_static_guard_detects_unsafe_patterns_in_synthetic_fixtures():
    fixtures = {
        "recursive delete": "import shutil\nshutil.rmtree(target)",
        "path rename": "from pathlib import Path\nPath('a').rename('b')",
        "os remove": "import os\nos.remove(target)",
        "os system": "import os\nos.system('echo unsafe')",
        "old rename": "import os\nos.rename('a', 'b')",
        "shell true": "import subprocess\nsubprocess.run(['tool'], shell=True)",
        "shim": "import subprocess\nsubprocess.run(['tool.cmd'])",
    }
    for label, source in fixtures.items():
        assert _unsafe_calls(source), f"static guard missed {label}"
