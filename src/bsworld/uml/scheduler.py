# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BSWorld's policy for a UML guest's turns on a topology's BabbleSim clock."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from bsuml.timetravel import UML_TIMEOUT

if TYPE_CHECKING:
    import asyncio

    from bsuml.timetravel import TimeTravelCalendar

_NS_PER_US = 1_000


class SchedulerLoop(Protocol):
    """Minimal simulation-loop surface required by ``TimeTravelScheduler``."""

    @property
    def now_us(self) -> int: ...

    def call_at_us(
        self,
        deadline_us: int,
        callback: Callable[..., Any],
        /,
        *args: Any,
    ) -> asyncio.Handle: ...

    def when_idle(self) -> asyncio.Future[None]: ...

    def next_work_us(self) -> int: ...

    def is_closed(self) -> bool: ...


class TimeTravelScheduler:
    """Run one UML guest when simulation time reaches its requests.

    UML counts nanoseconds while BabbleSim grants microseconds, so the guest
    runs when its loop's ``now_us`` reaches the microsecond containing its
    request. The guest's loop is its Controller's loop, whose time includes a
    pause inside a TX or RX. That loop holds the Controller's PHY turn while
    the guest runs, so PHY devices do not run and act again only at the next
    microsecond.

    A waiting guest's output goes to the Controller first. The loop then
    drains ready work at that tick before sending input to the guest and
    granting its turn. The PHY request and clock advance wait until then.

    FREE_UNTIL, how far the guest may run on its own, is therefore at least
    the end of that microsecond. It reaches on to the loop's
    ``next_work_us()``, since the Controller does not act before then. The
    guest reports its time with UPDATE before it notifies a device: it is held
    there until simulation time reaches that microsecond, and FREE_UNTIL
    shrinks to its end, since the world may answer in the next one.

    Guests interact only through their Controllers, so each guest is
    scheduled on its own.
    """

    def __init__(self, loop: SchedulerLoop, calendar: TimeTravelCalendar) -> None:
        self.loop = loop
        self.calendar = calendar
        self._turn_handle: asyncio.Handle | asyncio.Future[None] | None = None
        self._due_us: int | None = None
        self._turn_active = False
        self._stopped = False

    def now_ns(self) -> int:
        """The current simulation time, for the guest's calendar."""
        return self.loop.now_us * _NS_PER_US

    def start(self) -> None:
        """Schedule the connected guest's first turn."""
        self._arm(immediate=self.calendar.has_guest_input)

    def stop(self) -> None:
        self._stopped = True
        if self._turn_handle is not None:
            if not self.loop.is_closed():
                self._turn_handle.cancel()
            self._turn_handle = None

    def io_ready(self) -> None:
        """Give the guest a turn now to handle ready device I/O."""
        self._arm(immediate=True)

    def _arm(self, *, immediate: bool = False) -> None:
        if self._turn_active or self._stopped or self.loop.is_closed():
            return
        due_us: int | None
        if immediate:
            due_us = self.loop.now_us
        else:
            next_ns = self.calendar.next_ns
            due_us = None if next_ns is None else next_ns // _NS_PER_US
        if due_us == self._due_us:
            return
        if self._turn_handle is not None:
            self._turn_handle.cancel()
        self._due_us = due_us
        self._turn_handle = (
            None if due_us is None else self.loop.call_at_us(due_us, self._turn)
        )

    def _turn(self) -> None:
        self._due_us = None
        self._turn_active = True
        self.calendar.service_guest_output()
        self._wait_for_idle(None)

    def _wait_for_idle(self, update_ns: int | None) -> None:
        def run_when_idle(ready: asyncio.Future[None]) -> None:
            if ready is self._turn_handle and not ready.cancelled():
                self._turn_handle = None
                self._run(update_ns)

        ready = self._turn_handle = self.loop.when_idle()
        ready.add_done_callback(run_when_idle)

    def _run(self, update_ns: int | None) -> None:
        """Run the guest in this microsecond, from the UPDATE at ``update_ns``
        it is held at, if any."""
        deadline = time.monotonic() + UML_TIMEOUT
        now_us = self.loop.now_us
        end_ns = (now_us + 1) * _NS_PER_US
        if update_ns is None:
            self.calendar.deliver_guest_input(deadline)
            request_ns = self.calendar.request_ns
            if request_ns is None or request_ns // _NS_PER_US > now_us:
                self._turn_active = False
                self._arm()
                return
            free_until_ns = max(end_ns, self.loop.next_work_us() * _NS_PER_US)
            update_ns = self.calendar.resume(free_until_ns, deadline)
        while update_ns is not None:
            if (update_us := update_ns // _NS_PER_US) > now_us:
                self._turn_handle = self.loop.call_at_us(
                    update_us, self._wait_for_idle, update_ns
                )
                return
            update_ns = self.calendar.proceed(end_ns, deadline)
        self._turn_active = False
        self._arm(immediate=self.calendar.has_guest_input)


__all__ = ["SchedulerLoop", "TimeTravelScheduler"]
