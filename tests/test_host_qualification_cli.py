from __future__ import annotations

import sys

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
