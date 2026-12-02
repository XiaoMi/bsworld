# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BSWorld's policy for a UML guest's turns on a topology's BabbleSim clock."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from bsuml.timetravel import UML_TIMEOUT

if TYPE_CHECKING:
    import asyncio

    from bsclock import SimulationClock
    from bsuml.timetravel import TimeTravelCalendar

_US_PER_SECOND = 1_000_000
_NS_PER_US = 1_000


class TimeTravelScheduler:
    """Run one UML guest when simulation time reaches its requests.

    UML counts nanoseconds while BabbleSim grants microseconds, so the guest
    runs when the clock reaches the microsecond containing its request. The
    pytest loop holds its PHY turn while the guest runs, so Controllers and
    other PHY devices do not run, and act again only at the next microsecond.
    FREE_UNTIL, how far the guest may run on its own, is therefore the end of
    that microsecond. Guests interact only through their Controllers, so each
    guest is scheduled on its own.
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        clock: SimulationClock,
        calendar: TimeTravelCalendar,
    ) -> None:
        self.loop = loop
        self.clock = clock
        self.calendar = calendar
        self._timer: asyncio.TimerHandle | None = None
        self._due_us: int | None = None
        self._running = False
        self._stopped = False

    def now_ns(self) -> int:
        """The current simulation time, for the guest's calendar."""
        return self.clock.now_us * _NS_PER_US

    def start(self) -> None:
        """Schedule the connected guest, and run it at once if it is due."""
        self._arm()
        if self._due_us == self.clock.now_us:
            self._turn()

    def stop(self) -> None:
        self._stopped = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def io_ready(self) -> None:
        """Give the guest a turn now to handle ready device I/O."""
        self._arm(now=True)

    def _arm(self, *, now: bool = False) -> None:
        if self._running or self._stopped or self.loop.is_closed():
            return
        next_ns = self.calendar.next_ns
        due_us = (
            self.clock.now_us
            if now
            else None
            if next_ns is None
            else next_ns // _NS_PER_US
        )
        if due_us == self._due_us:
            return
        if self._timer is not None:
            self._timer.cancel()
        self._due_us = due_us
        self._timer = (
            None
            if due_us is None
            else self.loop.call_at(due_us / _US_PER_SECOND, self._turn)
        )

    def _turn(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = self._due_us = None
        self._running = True
        deadline = time.monotonic() + UML_TIMEOUT
        try:
            now_us = self.clock.now_us
            while True:
                self.calendar.service_idle(deadline)
                request_ns = self.calendar.request_ns
                if request_ns is None or request_ns // _NS_PER_US > now_us:
                    return
                free_until_ns = (request_ns // _NS_PER_US + 1) * _NS_PER_US
                self.calendar.resume(free_until_ns, deadline)
        finally:
            self._running = False
            self._arm()


__all__ = ["TimeTravelScheduler"]
