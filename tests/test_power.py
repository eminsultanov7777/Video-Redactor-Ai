from __future__ import annotations

import asyncio
import threading

from src.runtime.power import ES_CONTINUOUS, ES_SYSTEM_REQUIRED, PowerManagement


def test_power_request_is_set_and_cleared_on_same_owner_thread():
    calls: list[tuple[int, int]] = []

    def setter(flags: int) -> int:
        calls.append((threading.get_ident(), flags))
        return 1

    async def exercise():
        power = PowerManagement(setter)
        async with power.active_operation():
            assert len(calls) == 1
        await power.close()

    asyncio.run(exercise())
    assert len(calls) == 2
    assert calls[0][0] == calls[1][0]
    assert calls[0][1] == ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    assert calls[1][1] == ES_CONTINUOUS


def test_nested_power_requests_clear_only_after_last_operation():
    calls: list[int] = []
    power = PowerManagement(lambda flags: calls.append(flags) or 1)

    async def exercise():
        async with power.active_operation():
            async with power.active_operation():
                assert len(calls) == 1
        assert calls[-1] == ES_CONTINUOUS
        await power.close()

    asyncio.run(exercise())
    assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]


def test_close_during_active_operation_does_not_double_clear():
    calls: list[int] = []
    power = PowerManagement(lambda flags: calls.append(flags) or 1)

    async def exercise():
        async with power.active_operation():
            await power.close()
        assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]

    asyncio.run(exercise())
