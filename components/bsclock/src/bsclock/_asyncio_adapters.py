# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The selector and timer handles used by the simulation event loop."""

from __future__ import annotations

import asyncio
import selectors
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .event_loop import SimulationEventLoop


class _SimulationSelector(selectors.DefaultSelector):
    """Poll I/O at the current simulation time; let the loop pass time when idle."""

    def __init__(self, idle: Callable[[], None]):
        super().__init__()
        self._on_idle: Callable[[], None] | None = idle

    def close(self) -> None:
        self._on_idle = None
        super().close()

    def select(self, timeout: float | None = None):
        # Run ready I/O callbacks at the current time before time passes.
        ready = super().select(0)
        if ready or (timeout is not None and timeout <= 0) or self._on_idle is None:
            return ready
        self._on_idle()
        # Time may have passed, and I/O may be ready at the new time.
        return super().select(0)


class _SimulationHandle(asyncio.Handle):
    __slots__ = ()

    _loop: SimulationEventLoop

    def cancel(self) -> None:
        self._loop._simulation_timers.cancel(self)
        super().cancel()


class _AsyncioTimerHandle(asyncio.TimerHandle):
    __slots__ = ()

    _loop: SimulationEventLoop

    def cancel(self) -> None:
        self._loop._simulation_timers.cancel(self)
        super().cancel()
