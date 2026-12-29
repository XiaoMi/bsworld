# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Adapt asyncio I/O and tasks to the integer simulation event loop."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextvars import Context, copy_context
from inspect import iscoroutinefunction
from math import inf, isinf, isnan
from typing import Any, TypeVarTuple

from ..clock import MICROSECONDS_PER_SECOND, SimulationClock
from ..event_loop import DEFAULT_MAX_IDLE_STEP_US, SimulationEventLoop
from ._dispatch import (
    _AsyncioTimerHandle,
    _SimulationHandle,
    _SimulationSelector,
    _TimerDispatch,
)

_Ts = TypeVarTuple('_Ts')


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


class AsyncioSimulationEventLoop(asyncio.SelectorEventLoop):
    """An asyncio event loop whose time is `clock` for its whole life.

    Create the loop once the clock is ready to grant time, and close it before
    the clock closes. Use a plain asyncio loop for work on wall time, such as
    starting or stopping the simulation. Stop the work that runs on the loop
    while the clock can still advance: if the clock raises, the error propagates
    and the loop keeps using that clock.

    When no work is ready, the loop wakes one `when_idle()` waiter at the
    current tick. With no idle waiters it calls `idle()`, which advances the
    clock by up to `max_idle_step_us`. Subclasses that pass simulation time
    another way override `idle()`, using `idle_step_us()` and `io_fileno()`.
    """

    def __init__(
        self, clock: SimulationClock, max_idle_step_us: int = DEFAULT_MAX_IDLE_STEP_US
    ):
        self._idle_waiters: deque[asyncio.Future[None]] = deque()
        self._simulation_selector = _SimulationSelector(
            self._on_idle, self._enqueue_due_timers
        )
        super().__init__(selector=self._simulation_selector)
        try:
            self._simulation = SimulationEventLoop(clock, max_idle_step_us)
        except ValueError:
            super().close()
            raise

    def close(self) -> None:
        super().close()
        self._idle_waiters.clear()
        self._simulation.clear()

    def _on_idle(self) -> bool:
        """Handle an empty poll and report whether to poll for more I/O."""
        deadline_us = self.next_deadline_us()
        now_us = self.now_us
        if deadline_us is not None and deadline_us <= now_us:
            return False
        if self._dispatch_idle_work():
            return False
        self.idle(None if deadline_us is None else deadline_us - now_us)
        return True

    def _dispatch_idle_work(self) -> bool:
        """Wake one waiter and report whether work was scheduled at this tick."""
        while self._idle_waiters:
            waiter = self._idle_waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return True
        return False

    def _enqueue_due_timers(self) -> None:
        self._simulation.run_due(now_us=self.now_us)

    def next_deadline_us(self) -> int | None:
        """Earliest pending timer tick."""
        return self._simulation.next_deadline_us()

    def when_idle(self) -> asyncio.Future[None]:
        """Complete once current callbacks, due timers and polled I/O drain.

        An empty I/O poll marks the cutoff. I/O that arrives after it is
        polled on the next iteration. Waiters complete one at a time in order
        of registration. Cancel the future to remove it from consideration.
        """
        if self.is_closed():
            raise RuntimeError('Event loop is closed')
        waiter = self.create_future()
        self._idle_waiters.append(waiter)
        return waiter

    def has_idle_waiters(self) -> bool:
        """Return whether anyone is still waiting for an idle turn."""
        return any(not waiter.done() for waiter in self._idle_waiters)

    def idle(self, timeout_us: int | None) -> None:
        """Let simulation time pass while nothing is ready at the current time.

        `timeout_us` is the remaining time to the next timer in microseconds,
        or None without a timer. Advance the clock by `idle_step_us(timeout_us)`. I/O
        that becomes ready meanwhile is handled once this returns.
        """
        self._simulation.idle(timeout_us, now_us=self.now_us)

    def idle_step_us(self, timeout_us: int | None) -> int:
        """The bounded idle step, cut at the next timer or a supplied timeout."""
        return self._simulation.idle_step_us(timeout_us, now_us=self.now_us)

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
        return self._simulation.clock

    @property
    def max_idle_step_us(self) -> int:
        """The maximum idle simulation step in microseconds."""
        return self._simulation.max_idle_step_us

    @property
    def now_us(self) -> int:
        """The loop's simulation time in microseconds: `clock.now_us`."""
        return self._simulation.now_us

    def time(self) -> float:
        """Return `now_us` in seconds."""
        return self.now_us / MICROSECONDS_PER_SECOND

    def _check_timer_callback(self, callback: Callable[..., Any], method: str) -> None:
        if self.is_closed():
            raise RuntimeError('Event loop is closed')
        if not self.get_debug():
            return
        if self.is_running():
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is not self:
                raise RuntimeError(
                    'Non-thread-safe operation invoked on an event loop other '
                    'than the current one'
                )
        if asyncio.iscoroutine(callback) or iscoroutinefunction(callback):
            raise TypeError(f'coroutines cannot be used with {method}()')
        if not callable(callback):
            raise TypeError(
                f'a callable object was expected by {method}(), got {callback!r}'
            )

    def _schedule_asyncio_timer(
        self,
        when: float,
        deadline_us: int | None,
        callback: Callable[..., Any],
        args: tuple[Any, ...],
        context: Context | None,
    ) -> asyncio.TimerHandle:
        if context is None:
            context = copy_context()
        handle = _AsyncioTimerHandle(when, callback, args, self, context)
        handle._dispatch = (
            self._register_timer(deadline_us, callback, args, context)
            if deadline_us is not None
            else None
        )
        return handle

    def _register_timer(
        self,
        deadline_us: int,
        callback: Callable[..., Any],
        args: tuple[Any, ...],
        context: Context,
    ) -> _TimerDispatch:
        dispatch = _TimerDispatch()
        dispatch.handle = self._simulation.call_at_us(
            deadline_us, dispatch.enqueue, self, callback, args, context
        )
        return dispatch

    def call_at(
        self,
        when: float,
        callback: Callable[[*_Ts], object],
        *args: *_Ts,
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
        callback: Callable[[*_Ts], object],
        *args: *_Ts,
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
        if context is None:
            context = copy_context()
        handle = _SimulationHandle(callback, args, self, context)
        handle._dispatch = self._register_timer(deadline_us, callback, args, context)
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
