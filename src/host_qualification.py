"""Run the current Windows host qualification and print a JSON report."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from src.runtime.interpreter import require_supported_python

require_supported_python()

from pydantic import ValidationError

from src.config.settings import (
    RuntimeSettings, configured_data_root_input, configured_limit_inputs, sanitized_validation_errors,
)
from src.runtime.atomic import atomic_write_text
from src.runtime.host import collect_host_facts, qualify_host


def main() -> int:
    parser = argparse.ArgumentParser(description="Qualify the configured Windows host")
    parser.add_argument("--output", type=Path, help="atomically write the JSON report to this path")
    args = parser.parse_args()
    try:
        settings = RuntimeSettings.load()
    except ValidationError as exc:
        root = Path(__file__).resolve().parents[1]
        configured_root = configured_data_root_input()
        payload = json.dumps(
            {
                "checked_at_utc": datetime.now(timezone.utc).isoformat(),
                "configuration_valid": False,
                "configuration_errors": sanitized_validation_errors(exc),
                "host_facts": collect_host_facts(data_root=Path(configured_root), repository_root=root),
                "configured_data_root": configured_root,
                "configured_limits": configured_limit_inputs(),
            },
            indent=2,
            ensure_ascii=False,
        ) + "\n"
        if args.output:
            atomic_write_text(args.output, payload)
        else:
            print(payload, file=sys.stderr, end="")
        return 2
    root = Path(__file__).resolve().parents[1]
    report = qualify_host(settings, root, root / "skills")
    payload = json.dumps(report.as_dict(), indent=2, ensure_ascii=False) + "\n"
    if args.output:
        atomic_write_text(args.output, payload)
    else:
        print(payload, end="")
    return 0 if report.global_ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
