# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""An asyncio event loop driven by an external simulation clock."""

from __future__ import annotations

import asyncio
import selectors
import time
from collections.abc import Callable
from contextvars import Context
from math import ulp
from typing import Any, Protocol

MICROSECONDS_PER_SECOND = 1_000_000

# Maximum idle simulation step; implementation policy in microseconds.
DEFAULT_MAX_STEP_US = 1000


class SimulationClock(Protocol):
    """A clock with integer microsecond timestamps and advance targets."""

    @property
    def now_us(self) -> int:
        """Current absolute time; `loop.time()` reads it while the clock is bound."""
        ...

    def advance_to_us(self, target_us: int) -> int:
        """Advance to `target_us`, update `now_us`, and return the granted time.

        The result must be greater than the time before the call, or the loop
        raises RuntimeError. Implementations may block while waiting.
        """
        ...


class _SimulationSelector(selectors.BaseSelector):
    def __init__(
        self,
        selector: selectors.BaseSelector,
        max_step_us: int,
        *,
        realtime: bool = False,
        on_idle: Callable[[int | None], bool] | None = None,
    ):
        if max_step_us <= 0:
            raise ValueError('max_step_us must be positive')
        self.delegate = selector
        self.clock: SimulationClock | None = None
        self.max_step_us = max_step_us
        self.realtime = realtime
        self.on_idle = on_idle
        # Wall-clock time paired with a simulation time; set at the first step.
        self._origin: tuple[float, int] | None = None

    def register(self, fileobj: Any, events: int, data: Any = None):
        return self.delegate.register(fileobj, events, data)

    def unregister(self, fileobj: Any):
        return self.delegate.unregister(fileobj)

    def modify(self, fileobj: Any, events: int, data: Any = None):
        return self.delegate.modify(fileobj, events, data)

    def get_map(self):
        return self.delegate.get_map()

    def close(self) -> None:
        self.on_idle = None
        self.delegate.close()

    def select(self, timeout: float | None = None):
        clock = self.clock
        on_idle = self.on_idle
        if clock is None and on_idle is None:
            return self.delegate.select(timeout)
        # Run ready I/O callbacks at the current time before advancing the clock.
        ready = self.delegate.select(0)
        if ready or (timeout is not None and timeout <= 0):
            return ready
        if on_idle is not None:
            deadline_us = (
                clock.now_us + round(timeout * MICROSECONDS_PER_SECOND)
                if clock is not None and timeout is not None
                else None
            )
            if on_idle(deadline_us):
                return []
        if clock is None:
            return self.delegate.select(timeout)
        step_us = (
            self.max_step_us
            if timeout is None
            else min(self.max_step_us, round(timeout * MICROSECONDS_PER_SECOND))
        )
        # A timer that rounds to zero is due now. Let asyncio dispatch it before
        # advancing the clock past pending work.
        if step_us == 0:
            return ready
        before = clock.now_us
        if self.realtime and (ready := self._wait_for_wall_clock(before + step_us)):
            return ready
        if clock.advance_to_us(before + step_us) <= before:
            raise RuntimeError('simulation clock did not advance')
        # A clock grant can make I/O ready; poll again at the new time.
        return self.delegate.select(0)

    def _wait_for_wall_clock(self, target_us: int):
        """Hold the clock until wall-clock time reaches target_us; return early I/O."""
        now = time.monotonic()
        if self._origin is None:
            self._origin = (now, self.clock.now_us)
        wall, simulated = self._origin
        due = wall + (target_us - simulated) / MICROSECONDS_PER_SECOND
        if due <= now:
            # Behind wall-clock time: continue from now instead of catching up.
            self._origin = (now, target_us)
            return []
        return self.delegate.select(due - now)


class SimulationEventLoop(asyncio.SelectorEventLoop):
    """Run asyncio timers on whole microseconds while a simulation clock is bound."""

    def __init__(
        self,
        max_step_us: int = DEFAULT_MAX_STEP_US,
        *,
        realtime: bool = False,
        on_idle: Callable[[int | None], bool] | None = None,
    ):
        self._simulation_selector = _SimulationSelector(
            selectors.DefaultSelector(),
            max_step_us,
            realtime=realtime,
            on_idle=on_idle,
        )
        self._wall_offset = 0.0
        super().__init__(selector=self._simulation_selector)
        self._wall_clock_resolution = self._clock_resolution

    @property
    def clock(self) -> SimulationClock | None:
        """The bound simulation clock, or None while using wall time."""
        return self._simulation_selector.clock

    @property
    def max_step_us(self) -> int:
        """The maximum idle simulation step in microseconds."""
        return self._simulation_selector.max_step_us

    def time(self) -> float:
        """Return `clock.now_us` in seconds while bound, or wall time otherwise."""
        clock = self._simulation_selector.clock
        return (
            time.monotonic() + self._wall_offset
            if clock is None
            else clock.now_us / MICROSECONDS_PER_SECOND
        )

    def call_at(
        self,
        when: float,
        callback: Callable[..., Any],
        *args: Any,
        context: Context | None = None,
    ) -> asyncio.TimerHandle:
        """Schedule in seconds, with whole microsecond deadlines while bound."""
        if self.clock is not None:
            nearest_us = round(when * MICROSECONDS_PER_SECOND)
            aligned = nearest_us / MICROSECONDS_PER_SECOND
            # Adding an integer-us delay to loop.time() can introduce roundoff.
            if abs(when - aligned) > 2 * ulp(when):
                raise ValueError(
                    'simulation timers require whole-microsecond deadlines'
                )
        return super().call_at(when, callback, *args, context=context)

    def bind_clock(self, clock: SimulationClock) -> None:
        """Drive the loop from `clock`.

        Raises RuntimeError if a clock is already bound or the loop has active
        timers. While bound, an idle loop advances the clock by up to
        `max_step_us`, even with no pending timer.
        """
        if self._simulation_selector.clock is not None:
            raise RuntimeError('a simulation clock is already bound')
        # Wall-time deadlines must not cross into the simulation time domain.
        if any(not timer.cancelled() for timer in self._scheduled):
            raise RuntimeError('cannot bind a simulation clock with active timers')
        self._simulation_selector.clock = clock
        self._simulation_selector._origin = None
        # Allow float roundoff at a due timer without admitting the next tick.
        self._clock_resolution = 0.5 / MICROSECONDS_PER_SECOND

    def unbind_clock(self) -> None:
        """Use wall time from the current simulation time, preserving deadlines."""
        clock = self.clock
        if clock is None:
            return
        self._wall_offset = clock.now_us / MICROSECONDS_PER_SECOND - time.monotonic()
        self._simulation_selector.clock = None
        self._clock_resolution = self._wall_clock_resolution

    def run_forever(self) -> None:
        try:
            super().run_forever()
        except BaseException:
            if self.clock is not None:
                # A failed clock cannot complete its timers. Drop them so asyncio
                # can finalize tasks on wall time without firing their callbacks.
                for timer in self._scheduled:
                    timer.cancel()
                self.unbind_clock()
            raise
