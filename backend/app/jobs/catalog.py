"""The job types this installation can run (handlers are added per milestone)."""

from __future__ import annotations

from app.config import Settings
from app.jobs.runtime import HandlerRegistry


def default_registry(settings: Settings) -> HandlerRegistry:
    """Job types available to the worker and, where marked user-startable, to the API."""
    return HandlerRegistry()
