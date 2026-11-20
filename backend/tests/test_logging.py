from __future__ import annotations

import logging

from app.runtime.logging_setup import configure_logging


def test_structured_log_output_redacts_known_and_pattern_secrets(tmp_path):
    known = "private-test-credential"
    logger = configure_logging(tmp_path, [known])
    logger.info("credential=%s api_key=abc123456789", known)
    try:
        raise RuntimeError(f"request failed with {known}")
    except RuntimeError:
        logger.exception("worker exception")
    for handler in logging.getLogger().handlers:
        if getattr(handler, "_studio_handler", False):
            handler.flush()
    output = (tmp_path / "backend.log").read_text(encoding="utf-8")
    assert known not in output
    assert "abc123456789" not in output
    assert "private-test-credential" not in output
    assert "request failed with private-test-credential" not in output
    assert "[REDACTED]" in output
