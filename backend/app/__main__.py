"""Command line: ``python -m app <command>``.

The interpreter guard runs before any third-party import.
"""

from app.runtime.interpreter import require_supported_python

require_supported_python()

from app.cli import main  # noqa: E402

raise SystemExit(main())
