from __future__ import annotations

import ast
from pathlib import Path


SOURCE_ROOT = Path(__file__).parents[1] / "src"


def test_application_source_has_no_prohibited_execution_or_nonatomic_replace_patterns():
    violations: list[str] = []
    subprocess_names = {"Popen", "run", "call", "check_call", "check_output"}
    for path in SOURCE_ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if any(keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
                   for keyword in node.keywords):
                violations.append(f"{path}: shell=True")
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "os" and node.func.attr == "rename":
                    violations.append(f"{path}: os.rename")
                if node.func.value.id == "subprocess" and node.func.attr in subprocess_names and node.args:
                    command = node.args[0]
                    for item in ast.walk(command):
                        if isinstance(item, ast.Constant) and isinstance(item.value, str):
                            if item.value.lower().endswith((".cmd", ".bat")):
                                violations.append(f"{path}: shim execution path {item.value}")
    assert not violations, "\n".join(violations)
