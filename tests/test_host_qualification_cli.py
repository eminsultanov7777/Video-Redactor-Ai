from __future__ import annotations

import sys
import json

import pytest

import src.host_qualification as cli
from src.runtime.host import CheckResult, QualificationReport


def _report(ready: bool) -> QualificationReport:
    return QualificationReport(
        checked_at_utc="now", platform="test", data_root="C:\\test", global_ready=ready,
        checks=(CheckResult("example", ready, True, "test"),), profiles={},
    )


def test_host_qualification_cli_returns_host_failure_code_and_writes_json(tmp_path, monkeypatch):
    class Settings:
        @classmethod
        def load(cls):
            return object()

    monkeypatch.setattr(cli, "RuntimeSettings", Settings)
    monkeypatch.setattr(cli, "qualify_host", lambda *_args, **_kwargs: _report(False))
    output = tmp_path / "host.json"
    monkeypatch.setattr(sys, "argv", ["host_qualification", "--output", str(output)])
    assert cli.main() == 1
    assert '"global_ready": false' in output.read_text(encoding="utf-8")


def test_host_qualification_cli_returns_success_code(monkeypatch, capsys):
    class Settings:
        @classmethod
        def load(cls):
            return object()

    monkeypatch.setattr(cli, "RuntimeSettings", Settings)
    monkeypatch.setattr(cli, "qualify_host", lambda *_args, **_kwargs: _report(True))
    monkeypatch.setattr(sys, "argv", ["host_qualification"])
    assert cli.main() == 0
    assert '"global_ready": true' in capsys.readouterr().out


def test_host_qualification_cli_returns_configuration_error_code(monkeypatch, capsys):
    class Settings:
        @classmethod
        def load(cls):
            from src.config.settings import RuntimeSettings

            return RuntimeSettings(_env_file=None)

    monkeypatch.setattr(cli, "RuntimeSettings", Settings)
    monkeypatch.setattr(cli, "collect_host_facts", lambda **_kwargs: {"python_version": "3.13.14"})
    monkeypatch.setattr(cli, "configured_limit_inputs", lambda: {"WORKER_CONCURRENCY": None})
    monkeypatch.setattr(sys, "argv", ["host_qualification"])
    assert cli.main() == 2
    output = capsys.readouterr().err
    assert "configuration_errors" in output
    assert "python_version" in output
    assert '"WORKER_CONCURRENCY": null' in output


@pytest.mark.parametrize("source", ["environment", "dotenv"])
def test_invalid_configuration_reports_only_configured_data_root(tmp_path, monkeypatch, source):
    from pydantic import ValidationError
    from src.config import settings as settings_module

    configured = tmp_path / f"configured-{source}"
    env_file = tmp_path / "secrets" / ".env"
    env_file.parent.mkdir()
    env_file.write_text(f"DATA_ROOT={configured}\n", encoding="utf-8")
    monkeypatch.setattr(settings_module, "_env_files_for_data_root", lambda: (env_file,))
    monkeypatch.delenv("DATA_ROOT", raising=False)
    if source == "environment":
        monkeypatch.setenv("DATA_ROOT", str(configured))
    else:
        monkeypatch.delenv("DATA_ROOT", raising=False)

    class InvalidSettings:
        @classmethod
        def load(cls):
            raise ValidationError.from_exception_data(
                "RuntimeSettings", [{"type": "missing", "loc": ("WORKER_CONCURRENCY",), "input": None}]
            )

    facts_seen = []
    monkeypatch.setattr(cli, "RuntimeSettings", InvalidSettings)
    monkeypatch.setattr(cli, "collect_host_facts", lambda **kwargs: facts_seen.append(kwargs) or {"disk": None})
    monkeypatch.setattr(cli, "configured_data_root_input", settings_module.configured_data_root_input)
    output_file = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["host_qualification", "--output", str(output_file)])
    assert cli.main() == 2
    report = json.loads(output_file.read_text(encoding="utf-8"))
    assert report["configured_data_root"] == str(configured)
    assert facts_seen[0]["data_root"] == configured
    assert not configured.exists()


def test_environment_data_root_overrides_dotenv(tmp_path, monkeypatch):
    from src.config import settings as settings_module

    env_file = tmp_path / ".env"
    env_file.write_text("DATA_ROOT=C:\\dotenv-root\n", encoding="utf-8")
    monkeypatch.setattr(settings_module, "_env_files_for_data_root", lambda: (env_file,))
    monkeypatch.setenv("DATA_ROOT", "C:\\environment-root")
    assert settings_module.configured_data_root_input() == "C:\\environment-root"
