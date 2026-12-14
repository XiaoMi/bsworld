# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""An asyncio event loop that runs on a simulation clock."""

from __future__ import annotations

import asyncio
import selectors
from collections.abc import Callable
from contextvars import Context
from math import ulp
from typing import Any, Protocol

MICROSECONDS_PER_SECOND = 1_000_000

# Maximum idle simulation step; implementation policy in microseconds.
DEFAULT_MAX_IDLE_STEP_US = 1000


class SimulationClock(Protocol):
    """A clock with integer microsecond timestamps and advance targets."""

    @property
    def now_us(self) -> int:
        """Current absolute time; the loop's `now_us` reads it."""
        ...

    def advance_to_us(self, target_us: int) -> int:
        """Advance to `target_us`, update `now_us`, and return the granted time.

        The result must be greater than the time before the call, or the loop
        raises RuntimeError. Implementations may block while waiting.
        """
        ...


class _SimulationSelector(selectors.DefaultSelector):
    """Poll I/O at the current simulation time; let the loop pass time when idle."""

    def __init__(self, idle: Callable[[float | None], None]):
        super().__init__()
        self._on_idle: Callable[[float | None], None] | None = idle

    def close(self) -> None:
        self._on_idle = None
        super().close()

    def select(self, timeout: float | None = None):
        # Run ready I/O callbacks at the current time before time passes.
        ready = super().select(0)
        if ready or (timeout is not None and timeout <= 0) or self._on_idle is None:
            return ready
        self._on_idle(timeout)
        # Time may have passed, and I/O may be ready at the new time.
        return super().select(0)


class SimulationEventLoop(asyncio.SelectorEventLoop):
    """An asyncio event loop whose time is `clock` for its whole life.

    Create the loop once the clock is ready to grant time, and close it before
    the clock closes. Use a plain asyncio loop for work on wall time, such as
    starting or stopping the simulation. Stop the work that runs on the loop
    while the clock can still advance: if the clock raises, the error propagates
    and the loop keeps using that clock.

    When nothing is ready at the current time, the loop calls `idle()`, which
    advances the clock by up to `max_idle_step_us`. Subclasses that pass
    simulation time another way override `idle()`, using `idle_step_us()` and
    `io_fileno()`.
    """

    def __init__(
        self, clock: SimulationClock, max_idle_step_us: int = DEFAULT_MAX_IDLE_STEP_US
    ):
        self._clock = clock
        self._max_idle_step_us = max_idle_step_us
        self._simulation_selector = _SimulationSelector(self.idle)
        super().__init__(selector=self._simulation_selector)
        if type(max_idle_step_us) is not int or max_idle_step_us <= 0:
            self.close()
            raise ValueError('max_idle_step_us must be a positive integer')
        # asyncio runs timers before time() + _clock_resolution. It has no public
        # API for this window; CPython's own virtual-time test loop sets it too.
        # Half a microsecond admits float roundoff at a due timer, at any
        # simulation time, without admitting the next tick.
        self._clock_resolution = 0.5 / MICROSECONDS_PER_SECOND

    def idle(self, timeout: float | None) -> None:
        """Let simulation time pass while nothing is ready at the current time.

        `timeout` is the time to the next timer in seconds, or None without
        one. Advance the clock by `idle_step_us(timeout)`. I/O that becomes
        ready meanwhile is handled once this returns.
        """
        step_us = self.idle_step_us(timeout)
        if step_us == 0:
            # A timer that rounds to zero is due now; let asyncio run it.
            return
        before = self.now_us
        if self._clock.advance_to_us(before + step_us) <= before:
            raise RuntimeError('simulation clock did not advance')

    def idle_step_us(self, timeout: float | None) -> int:
        """The idle step for `timeout`: `max_idle_step_us`, cut at the next timer.

        It is 0 when the next timer is due now, after rounding to microseconds.
        """
        if timeout is None:
            return self._max_idle_step_us
        return min(self._max_idle_step_us, round(timeout * MICROSECONDS_PER_SECOND))

    def io_fileno(self) -> int:
        """A descriptor that is readable while the loop has I/O ready.

        A subclass that waits on wall time in `idle()` selects it, with any
        descriptor of its own, so that the loop's own I/O ends the wait.
        """
        return self._simulation_selector.fileno()

    @property
    def uses_simulation_time(self) -> bool:
        """Always True: on this loop, simulation time passes while a task waits.

        A library that does not import BSClock can recognize the loop with
        `getattr(loop, 'uses_simulation_time', False)`.
        """
        return True

    @property
    def clock(self) -> SimulationClock:
        """The simulation clock this loop runs on."""
        return self._clock

    @property
    def max_idle_step_us(self) -> int:
        """The maximum idle simulation step in microseconds."""
        return self._max_idle_step_us

    @property
    def now_us(self) -> int:
        """The loop's simulation time in microseconds: `clock.now_us`."""
        return self._clock.now_us

    def time(self) -> float:
        """Return `now_us` in seconds."""
        return self.now_us / MICROSECONDS_PER_SECOND

    def call_at(
        self,
        when: float,
        callback: Callable[..., Any],
        *args: Any,
        context: Context | None = None,
    ) -> asyncio.TimerHandle:
        """Schedule in seconds; deadlines must be whole microseconds."""
        nearest_us = round(when * MICROSECONDS_PER_SECOND)
        aligned = nearest_us / MICROSECONDS_PER_SECOND
        # Adding an integer-us delay to loop.time() can introduce roundoff.
        if abs(when - aligned) > 2 * ulp(when):
            raise ValueError('simulation timers require whole-microsecond deadlines')
        return super().call_at(aligned, callback, *args, context=context)
