"""UTF-8 rotating logs with redaction of known credentials and token patterns."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable


_PATTERNS = (
    re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?i)Bearer\s+\S+"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)=\S+"),
    re.compile(r"(?i)upload_id=\S+"),
)


class SecretRedactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets = tuple(sorted({value for value in secrets if len(value) >= 4}, key=len, reverse=True))

    def redact(self, text: str) -> str:
        redacted = text
        for secret in self._secrets:
            redacted = redacted.replace(secret, "[REDACTED]")
        for pattern in _PATTERNS:
            redacted = pattern.sub("[REDACTED]", redacted)
        return redacted


class RedactionFilter(logging.Filter):
    def __init__(self, redactor: SecretRedactor) -> None:
        super().__init__()
        self.redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = self.redactor.redact(record.getMessage())
        except Exception:
            record.msg = "[LOG MESSAGE REDACTION FAILED]"
        record.args = ()
        if record.exc_text:
            record.exc_text = self.redactor.redact(record.exc_text)
        return True


class RedactingFormatter(logging.Formatter):
    def __init__(self, fmt: str, redactor: SecretRedactor) -> None:
        super().__init__(fmt)
        self.redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        return self.redactor.redact(super().format(record))


def configure_logging(log_dir: Path, secrets: Iterable[str] = (), *, filename: str = "backend.log") -> logging.Logger:
    """Each process writes its own file; rotating one file from two processes is unsafe on Windows."""
    log_dir.mkdir(parents=True, exist_ok=True)
    redactor = SecretRedactor(secrets)
    handler = RotatingFileHandler(
        log_dir / filename,
        maxBytes=5_000_000,
        backupCount=4,
        encoding="utf-8",
        errors="replace",
    )
    handler.addFilter(RedactionFilter(redactor))
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s", redactor))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Avoid duplicate handlers when test lifespans are repeatedly entered.
    for existing in list(root.handlers):
        if getattr(existing, "_studio_handler", False):
            root.removeHandler(existing)
            existing.close()
    handler._studio_handler = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return logging.getLogger("studio")
