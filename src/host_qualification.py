"""Run the current Windows host qualification and print a JSON report."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from src.config.settings import RuntimeSettings, sanitized_validation_errors
from src.runtime.atomic import atomic_write_text
from src.runtime.host import qualify_host


def main() -> int:
    parser = argparse.ArgumentParser(description="Qualify the configured Windows host")
    parser.add_argument("--output", type=Path, help="atomically write the JSON report to this path")
    args = parser.parse_args()
    try:
        settings = RuntimeSettings.load()
    except ValidationError as exc:
        print(json.dumps({"configuration_errors": sanitized_validation_errors(exc)}, indent=2), file=sys.stderr)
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
