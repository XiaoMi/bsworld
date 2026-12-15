# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""An asyncio event loop that runs on a simulation clock."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextvars import Context
from math import inf, isinf, isnan
from typing import Any

from ._asyncio_adapters import (
    _AsyncioTimerHandle,
    _SimulationHandle,
    _SimulationSelector,
)
from ._timers import SimulationTimers
from .clock import MICROSECONDS_PER_SECOND, SimulationClock

# Maximum idle simulation step; implementation policy in microseconds.
DEFAULT_MAX_IDLE_STEP_US = 1000


def _delay_us(seconds: float) -> int:
    if seconds <= 0:
        return 0
    scaled = seconds * MICROSECONDS_PER_SECOND
    if scaled == inf:
        # A finite float large enough to overflow here is already a whole second.
        return int(seconds) * MICROSECONDS_PER_SECOND
    return max(1, round(scaled))


def _deadline_us(when: float) -> int:
    whole_seconds = int(when)
    # Scaling the full timestamp can round away the fractional microsecond.
    fraction_us = round((when - whole_seconds) * MICROSECONDS_PER_SECOND)
    tick = whole_seconds * MICROSECONDS_PER_SECOND + fraction_us
    if tick / MICROSECONDS_PER_SECOND >= when:
        return tick
    # Round deadlines between ticks up, even if the product rounded down.
    numerator, denominator = when.as_integer_ratio()
    return -(-numerator * MICROSECONDS_PER_SECOND // denominator)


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
        self._simulation_timers = SimulationTimers[asyncio.Handle]()
        self._simulation_selector = _SimulationSelector(self._on_idle)
        super().__init__(selector=self._simulation_selector)
        if type(max_idle_step_us) is not int or max_idle_step_us <= 0:
            self.close()
            raise ValueError('max_idle_step_us must be a positive integer')

    def close(self) -> None:
        super().close()
        self._simulation_timers.clear()

    def _on_idle(self) -> None:
        deadline_us = self._next_timer_us()
        now_us = self.now_us
        if deadline_us is None:
            self.idle(None)
        elif deadline_us > now_us:
            self.idle((deadline_us - now_us) / MICROSECONDS_PER_SECOND)

    def _process_events(self, event_list) -> None:
        super()._process_events(event_list)
        self._ready.extend(self._simulation_timers.pop_due(self.now_us))

    def _next_timer_us(self) -> int | None:
        """Earliest pending timer tick."""
        return self._simulation_timers.next_deadline_us()

    def _next_callback_us(self) -> int | None:
        """Current tick if a callback is ready, otherwise the next timer tick."""
        if any(not handle.cancelled() for handle in self._ready):
            return self.now_us
        return self._next_timer_us()

    def idle(self, timeout: float | None) -> None:
        """Let simulation time pass while nothing is ready at the current time.

        `timeout` is the remaining time to the next timer in seconds, or None
        without a timer. Advance the clock by `idle_step_us(timeout)`. I/O
        that becomes ready meanwhile is handled once this returns.
        """
        step_us = self.idle_step_us(timeout)
        if step_us == 0:
            # A timer is due now. The loop will dispatch it after the poll.
            return
        before = self.now_us
        if self._clock.advance_to_us(before + step_us) <= before:
            raise RuntimeError('simulation clock did not advance')

    def idle_step_us(self, timeout: float | None) -> int:
        """The bounded idle step, cut at the next timer or a supplied timeout."""
        step_us = self._max_idle_step_us
        deadline_us = self._next_timer_us()
        if deadline_us is not None:
            step_us = min(step_us, max(0, deadline_us - self.now_us))
        # Quantize a float timeout only when it can shorten the integer step.
        if timeout is not None and not timeout >= step_us / MICROSECONDS_PER_SECOND:
            step_us = min(step_us, _delay_us(timeout))
        return step_us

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

    def _check_timer_callback(self, callback: Callable[..., Any], method: str) -> None:
        self._check_closed()
        if self.get_debug():
            self._check_thread()
            self._check_callback(callback, method)

    def _schedule_asyncio_timer(
        self,
        when: float,
        deadline_us: int | None,
        callback: Callable[..., Any],
        args: tuple[Any, ...],
        context: Context | None,
    ) -> asyncio.TimerHandle:
        handle = _AsyncioTimerHandle(when, callback, args, self, context)
        if handle._source_traceback:
            del handle._source_traceback[-2:]
        if deadline_us is not None:
            self._simulation_timers.schedule(deadline_us, handle)
        return handle

    def call_at(
        self,
        when: float,
        callback: Callable[..., Any],
        *args: Any,
        context: Context | None = None,
    ) -> asyncio.TimerHandle:
        """Adapt an asyncio deadline in seconds to the simulation timer queue."""
        self._check_timer_callback(callback, 'call_at')
        if isnan(when):
            raise ValueError('when must not be NaN')
        if isinf(when):
            deadline_us = None if when > 0 else self.now_us
        else:
            deadline_us = _deadline_us(when)
            now_us = self.now_us
            if deadline_us > now_us and when <= now_us / MICROSECONDS_PER_SECOND:
                # Several integer ticks can share the current float timestamp.
                deadline_us = now_us
        return self._schedule_asyncio_timer(when, deadline_us, callback, args, context)

    def call_later(
        self,
        delay: float,
        callback: Callable[..., Any],
        *args: Any,
        context: Context | None = None,
    ) -> asyncio.TimerHandle:
        """Convert an asyncio delay to ticks before adding it to the clock."""
        if delay is None:
            raise TypeError('delay must not be None')
        self._check_timer_callback(callback, 'call_later')
        if isnan(delay):
            raise ValueError('delay must not be NaN')
        now_us = self.now_us
        when = now_us / MICROSECONDS_PER_SECOND + delay
        deadline_us = None if delay == inf else now_us + _delay_us(delay)
        return self._schedule_asyncio_timer(when, deadline_us, callback, args, context)

    def call_at_us(
        self,
        deadline_us: int,
        callback: Callable[..., Any],
        *args: Any,
        context: Context | None = None,
    ) -> asyncio.Handle:
        """Schedule a callback at an absolute integer simulation microsecond."""
        self._check_timer_callback(callback, 'call_at_us')
        if type(deadline_us) is not int:
            raise TypeError('deadline_us must be an integer')
        handle = _SimulationHandle(callback, args, self, context)
        if handle._source_traceback:
            del handle._source_traceback[-1]
        self._simulation_timers.schedule(deadline_us, handle)
        return handle

    async def sleep_until_us(self, deadline_us: int) -> None:
        """Suspend the current task until the given simulation microsecond."""
        future = self.create_future()

        def wake() -> None:
            if not future.done():
                future.set_result(None)

        handle = self.call_at_us(deadline_us, wake)
        try:
            await future
        finally:
            handle.cancel()
