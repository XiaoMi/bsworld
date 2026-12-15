# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The selector and timer handles used by the simulation event loop."""

from __future__ import annotations

import asyncio
import selectors
from collections.abc import Callable
from contextvars import Context
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..event_loop import SimulationTimer


class _SimulationSelector(selectors.DefaultSelector):
    """Poll I/O at the current simulation time; let the loop pass time when idle."""

    def __init__(self, idle: Callable[[], bool], enqueue_due: Callable[[], None]):
        super().__init__()
        self._on_idle: Callable[[], bool] | None = idle
        self._enqueue_due: Callable[[], None] | None = enqueue_due

    def close(self) -> None:
        self._on_idle = None
        self._enqueue_due = None
        super().close()

    def select(self, timeout: float | None = None):
        # Run ready I/O callbacks at the current time before time passes.
        ready = super().select(0)
        if self._on_idle is not None and not ready and (timeout is None or timeout > 0):
            if self._on_idle():
                # A clock advance or wall-time wait may have made I/O ready.
                ready = super().select(0)
        if self._enqueue_due is not None:
            self._enqueue_due()
        return ready


@dataclass(slots=True)
class _TimerDispatch:
    """Keep cancellation valid as a timer moves from BSClock to asyncio."""

    handle: SimulationTimer | asyncio.Handle | None = None

    def enqueue(
        self,
        loop: asyncio.AbstractEventLoop,
        callback: Callable[..., Any],
        args: tuple[Any, ...],
        context: Context,
    ) -> None:
        self.handle = loop.call_soon(callback, *args, context=context)

    def cancel(self) -> None:
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None


class _SimulationHandle(asyncio.Handle):
    __slots__ = ('_dispatch',)

    _dispatch: _TimerDispatch

    def cancel(self) -> None:
        self._dispatch.cancel()
        super().cancel()


class _AsyncioTimerHandle(asyncio.TimerHandle):
    __slots__ = ('_dispatch',)

    _dispatch: _TimerDispatch | None

    def cancel(self) -> None:
        if self._dispatch is not None:
            self._dispatch.cancel()
        super().cancel()
