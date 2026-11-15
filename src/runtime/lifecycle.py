"""Application lifecycle for configuration, host checks, lock, and safe shutdown."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from src.config.settings import RuntimeSettings, sanitized_validation_errors
from src.runtime.host import QualificationReport, qualify_host, require_qualified_host
from src.runtime.instance import SingleInstance
from src.runtime.logging_setup import configure_logging
from src.runtime.power import PowerManagement
from src.runtime.process import ProcessSupervisor, WindowsJobObject


class RuntimeStartupError(RuntimeError):
    pass


class ApplicationRuntime:
    def __init__(
        self,
        repository_root: Path,
        skills_root: Path,
        *,
        settings_loader: Callable[[], RuntimeSettings] = RuntimeSettings.load,
        host_qualifier: Callable[..., QualificationReport] = qualify_host,
        containment_factory: Callable[[], WindowsJobObject] = WindowsJobObject,
        power_factory: Callable[[], PowerManagement] = PowerManagement,
    ) -> None:
        self.repository_root = repository_root
        self.skills_root = skills_root
        self.settings_loader = settings_loader
        self.host_qualifier = host_qualifier
        self.containment_factory = containment_factory
        self.power_factory = power_factory
        self.settings: RuntimeSettings | None = None
        self.qualification: QualificationReport | None = None
        self.logger: logging.Logger = logging.getLogger("gta6cf")
        self.instance: SingleInstance | None = None
        self.containment: WindowsJobObject | None = None
        self.processes: ProcessSupervisor | None = None
        self.power: PowerManagement | None = None
        self._started = False

    def start(self) -> None:
        if sys.version_info < (3, 11):
            raise RuntimeStartupError("Python 3.11 or newer is required")
        try:
            settings = self.settings_loader()
        except ValidationError as exc:
            safe_errors = sanitized_validation_errors(exc)
            summary = "; ".join(f"{item['field']}: {item['message']}" for item in safe_errors)
            raise RuntimeStartupError(f"invalid runtime configuration: {summary}") from None
        self.settings = settings
        report = self.host_qualifier(settings, self.repository_root, self.skills_root)
        self.qualification = report
        require_qualified_host(report)

        # Logging is configured only after DATA_ROOT passed location and access
        # checks; malformed roots cannot redirect logs into the repository.
        self.logger = configure_logging(settings.data_root / "logs", settings.secret_values())
        self.instance = SingleInstance(settings.data_root / "run")
        self.instance.acquire()
        try:
            self.containment = self.containment_factory()
            self.processes = ProcessSupervisor(self.containment)
            self.power = self.power_factory()
            self.logger.info("runtime started; event loop=%s", type(asyncio.get_running_loop()).__name__ if _has_running_loop() else "not-running")
            self._started = True
        except BaseException:
            if self.containment is not None:
                try:
                    self.containment.close()
                except Exception:
                    self.logger.exception("failed to close process containment after startup failure")
                self.containment = None
                self.processes = None
            self.instance.release()
            self.instance = None
            raise

    async def stop(self) -> None:
        if not self._started:
            return
        errors: list[BaseException] = []
        if self.processes is not None:
            try:
                await self.processes.close()
            except BaseException as exc:
                errors.append(exc)
        if self.power is not None:
            try:
                await self.power.close()
            except BaseException as exc:
                errors.append(exc)
        if self.instance is not None:
            try:
                self.instance.release()
            except BaseException as exc:
                errors.append(exc)
        self._started = False
        if errors:
            self.logger.error("runtime shutdown encountered %d cleanup error(s)", len(errors))
            raise RuntimeError("runtime shutdown cleanup failed") from errors[0]
        self.logger.info("runtime stopped cleanly")


def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False
