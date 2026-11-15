"""Thread-affine Windows execution-state request lifecycle."""

from __future__ import annotations

import asyncio
import ctypes
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Callable, Iterator


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _native_set_state(flags: int) -> int:
    if os.name != "nt":
        return 1
    function = ctypes.windll.kernel32.SetThreadExecutionState
    function.argtypes = [ctypes.c_uint]
    function.restype = ctypes.c_uint
    return int(function(flags))


class PowerManagement:
    """Make enable and clear calls on one dedicated, stable owner thread."""

    def __init__(self, setter: Callable[[int], int] = _native_set_state) -> None:
        self._setter = setter
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gta6cf-power-owner")
        self._lock = asyncio.Lock()
        self._active = 0
        self._closed = False
        self._owner_thread_id: int | None = None

    def _call_on_owner(self, flags: int) -> int:
        thread_id = threading.get_ident()
        if self._owner_thread_id is None:
            self._owner_thread_id = thread_id
        elif self._owner_thread_id != thread_id:
            raise RuntimeError("SetThreadExecutionState owner thread changed")
        return self._setter(flags)

    async def _call(self, flags: int) -> None:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(self._executor, self._call_on_owner, flags)
        if result == 0:
            raise OSError("SetThreadExecutionState failed")

    @asynccontextmanager
    async def active_operation(self) -> Iterator[None]:
        async with self._lock:
            if self._closed:
                raise RuntimeError("power manager is closed")
            if self._active == 0:
                await self._call(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            self._active += 1
        try:
            yield
        finally:
            async with self._lock:
                # close() may run during an operation while the application is
                # shutting down. It clears the native state and resets the
                # count; the context finalizer must not decrement it again.
                if self._active > 0:
                    self._active -= 1
                if self._active == 0 and not self._closed:
                    await self._call(ES_CONTINUOUS)

    async def close(self) -> None:
        async with self._lock:
            if self._closed:
                return
            if self._active:
                await self._call(ES_CONTINUOUS)
                self._active = 0
            self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=True)
