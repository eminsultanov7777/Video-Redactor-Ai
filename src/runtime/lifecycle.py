"""Application lifecycle for configuration, host checks, lock, and safe shutdown."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from src.config.settings import RuntimeSettings, sanitized_validation_errors
from src.runtime.host import QualificationReport, qualify_host, require_qualified_host, validate_data_root
from src.runtime.instance import SingleInstance
from src.runtime.logging_setup import configure_logging
from src.runtime.power import PowerManagement
from src.runtime.process import ProcessSupervisor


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
        power_factory: Callable[[], PowerManagement] = PowerManagement,
    ) -> None:
        self.repository_root = repository_root
        self.skills_root = skills_root
        self.settings_loader = settings_loader
        self.host_qualifier = host_qualifier
        self.power_factory = power_factory
        self.settings: RuntimeSettings | None = None
        self.qualification: QualificationReport | None = None
        self.logger: logging.Logger = logging.getLogger("gta6cf")
        self.instance: SingleInstance | None = None
        self.processes: ProcessSupervisor | None = None
        self.power: PowerManagement | None = None
        self._started = False

    def start(self) -> None:
        try:
            settings = self.settings_loader()
        except ValidationError as exc:
            safe_errors = sanitized_validation_errors(exc)
            summary = "; ".join(f"{item['field']}: {item['message']}" for item in safe_errors)
            raise RuntimeStartupError(f"invalid runtime configuration: {summary}") from None
        self.settings = settings
        try:
            resolved_data_root = validate_data_root(settings.data_root, self.repository_root)
        except (ValueError, OSError) as exc:
            raise RuntimeStartupError(f"invalid DATA_ROOT: {exc}") from None
        self.instance = SingleInstance(resolved_data_root / "run")
        self.instance.acquire()
        try:
            # The lock is held before filesystem probes, tool probes, GPU/host
            # inventory or report writes. A competing instance exits here.
            report = self.host_qualifier(
                settings, self.repository_root, self.skills_root,
                resolved_data_root=resolved_data_root,
            )
            self.qualification = report
            require_qualified_host(report)
            self.logger = configure_logging(resolved_data_root / "logs", settings.secret_values())
            self.processes = ProcessSupervisor()
            self.power = self.power_factory()
            self.logger.info("runtime started; event loop=%s", type(asyncio.get_running_loop()).__name__ if _has_running_loop() else "not-running")
            self._started = True
        except BaseException:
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
