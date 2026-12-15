# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Drive scheduled callbacks on an integer microsecond timeline."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from ..clock import SimulationClock
from ._timers import SimulationTimers

DEFAULT_MAX_IDLE_STEP_US = 1000


class SimulationTimer:
    """A pending callback that can be cancelled."""

    __slots__ = ('_timers', '_order')

    def __init__(self, timers: SimulationTimers[Callable[[], Any]], order: int):
        self._timers: SimulationTimers[Callable[[], Any]] | None = timers
        self._order = order

    def cancel(self) -> None:
        """Remove the callback if it is still pending."""
        if self._timers is not None:
            self._timers.cancel(self._order)
            self._timers = None


class SimulationEventLoop:
    """Schedule callbacks and advance one simulation clock in microseconds."""

    def __init__(
        self, clock: SimulationClock, max_idle_step_us: int = DEFAULT_MAX_IDLE_STEP_US
    ):
        if type(max_idle_step_us) is not int or max_idle_step_us <= 0:
            raise ValueError('max_idle_step_us must be a positive integer')
        self._clock = clock
        self._max_idle_step_us = max_idle_step_us
        self._timers = SimulationTimers[Callable[[], Any]]()

    @property
    def clock(self) -> SimulationClock:
        """The clock that grants simulation time."""
        return self._clock

    @property
    def now_us(self) -> int:
        """The clock's current simulation microsecond."""
        return self._clock.now_us

    @property
    def max_idle_step_us(self) -> int:
        """The maximum idle step in microseconds."""
        return self._max_idle_step_us

    def call_at_us(
        self, deadline_us: int, callback: Callable[..., Any], *args: Any
    ) -> SimulationTimer:
        """Schedule a callback at an absolute integer microsecond."""
        if type(deadline_us) is not int:
            raise TypeError('deadline_us must be an integer')
        work = partial(callback, *args) if args else callback
        order = self._timers.schedule(deadline_us, work)
        return SimulationTimer(self._timers, order)

    def next_deadline_us(self) -> int | None:
        """The earliest pending deadline, including callbacks already due."""
        return self._timers.next_deadline_us()

    def run_due(self, *, now_us: int | None = None) -> None:
        """Run callbacks due at the given tick, defaulting to the clock's time."""
        for callback in self._timers.pop_due(self._current_tick(now_us)):
            callback()

    def idle_step_us(
        self, timeout_us: int | None = None, *, now_us: int | None = None
    ) -> int:
        """Bound an advance by the next deadline, the idle cap, and a timeout."""
        current_us = self._current_tick(now_us)
        step_us = self._max_idle_step_us
        deadline_us = self.next_deadline_us()
        if deadline_us is not None:
            step_us = min(step_us, max(0, deadline_us - current_us))
        if timeout_us is not None:
            if type(timeout_us) is not int:
                raise TypeError('timeout_us must be an integer or None')
            step_us = min(step_us, max(0, timeout_us))
        return step_us

    def idle(self, timeout_us: int | None = None, *, now_us: int | None = None) -> None:
        """Request one bounded advance from the clock."""
        before_us = self._current_tick(now_us)
        step_us = self.idle_step_us(timeout_us, now_us=before_us)
        if step_us and self._clock.advance_to_us(before_us + step_us) <= before_us:
            raise RuntimeError('simulation clock did not advance')

    def clear(self) -> None:
        """Discard pending callbacks."""
        self._timers.clear()

    def _current_tick(self, now_us: int | None) -> int:
        if now_us is None:
            return self.now_us
        if type(now_us) is not int:
            raise TypeError('now_us must be an integer or None')
        return now_us
