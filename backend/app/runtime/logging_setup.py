"""UTF-8 rotating logs with redaction of known credentials and token patterns."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable


_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"),  # Telegram bot token
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),  # Telegram bot token without the prefix
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),  # JWT
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),  # Google API key
    re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"),  # Google OAuth access token
    re.compile(r"\b1//0[0-9A-Za-z_-]{20,}"),  # Google OAuth refresh token
    re.compile(r"\b(?:sk|pk|rk|gsk|sk-or-v1|sk-ant)[-_][A-Za-z0-9_-]{16,}"),  # provider API keys
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"),  # GitHub tokens
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),  # Slack tokens
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS access key id
    re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|token|secret|password|"
               r"passwd|authorization)\s*[=:]\s*[\"']?[^\s\"',;&]+"),
    re.compile(r"(?i)[?&;](?:access_token|refresh_token|id_token|token|key|api_key|apikey|secret|signature|sig|"
               r"password|client_secret|code|upload_id)=[^&\s#]+"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"),  # credentials embedded in a URL
)


class SecretRedactor:
    """Replaces configured secret values and known credential shapes with ``[REDACTED]``."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets = tuple(sorted({value for value in secrets if len(value) >= 4}, key=len, reverse=True))

    def redact(self, text: str) -> str:
        redacted = text
        for secret in self._secrets:
            redacted = redacted.replace(secret, "[REDACTED]")
        for pattern in _PATTERNS:
            redacted = pattern.sub("[REDACTED]", redacted)
        return redacted

    def contains_secret(self, text: str) -> bool:
        return self.redact(text) != text

    def redact_value(self, value: object) -> object:
        """Recursively redact every string inside dicts, lists and tuples (keys included)."""
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {self.redact(str(key)): self.redact_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.redact_value(item) for item in value]
        return value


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
