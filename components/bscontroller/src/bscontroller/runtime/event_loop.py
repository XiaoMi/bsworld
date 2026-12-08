# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The event loop of a Controller and the Host in its thread."""

from __future__ import annotations

import asyncio
import select

from bsclock import (
    DEFAULT_MAX_IDLE_STEP_US,
    MICROSECONDS_PER_SECOND,
    SimulationClock,
    SimulationEventLoop,
)

__all__ = ['ControllerEventLoop']


class ControllerEventLoop(SimulationEventLoop):
    """A ``SimulationEventLoop`` on a Controller's radio time.

    Like any ``SimulationEventLoop``, the loop blocks for a PHY grant when
    nothing is ready. The radio's own PHY I/O blocks the thread too, so no
    simulation time passes while the PHY works.

    Before each TX, RX or wait, the radio awaits ``run_due_now()``: the work
    due then runs first, and the request ends or pauses at the next timer.
    Before a TX or RX starts, the radio passes time to each earlier timer
    itself and awaits it again there; at each pause, it awaits it again. That
    runs the work due then, such as the Host's, whose input reaches the
    Controller at once, and the radio checks right after it whether its role
    still wants the request.

    ``next_work_us()`` tells when the Controller can next act: at the next
    timer, or when its Link Layer runs again, as the radio's request plans.
    """

    def __init__(
        self, clock: SimulationClock, max_idle_step_us: int = DEFAULT_MAX_IDLE_STEP_US
    ):
        # The future that receives the next timer's deadline for the caller
        # waiting for the work due now.
        self._waiting: asyncio.Future[int | None] | None = None
        # When the Link Layer runs again on its own, as the radio planned.
        self._plan_us = 0
        self._shutdown_time_us: int | None = None
        super().__init__(clock, max_idle_step_us)

    @property
    def now_us(self) -> int:
        if self._shutdown_time_us is not None:
            return self._shutdown_time_us
        return super().now_us

    def finish(self) -> None:
        """Let async finalizers run without requesting another PHY grant."""
        self._shutdown_time_us = self.now_us

    async def run_due_now(self, plan_us: int | None = None) -> int | None:
        """Run the work due now; return the next timer's deadline.

        Returns once nothing is ready now, with the next timer's deadline, or
        None without a timer. A timer due now runs before this returns.

        A new request gives ``plan_us``, when it returns to the Link Layer
        unless a timer cuts it short; later calls for the same request keep it.
        """
        if self._waiting is not None:
            raise RuntimeError('a Controller can have only one pending PHY request')
        if plan_us is not None:
            self._plan_us = plan_us
        deadline = self._waiting = self.create_future()
        try:
            return await deadline
        finally:
            if self._waiting is deadline:
                self._waiting = None

    def next_work_us(self) -> int:
        """The earliest time the Controller can next act: now with work
        ready, else the next timer or when the Link Layer runs again, and no
        earlier than now."""
        # asyncio has no public API for its queues; cancelled handles stay in them.
        if any(not handle.cancelled() for handle in self._ready):
            return self.now_us
        timers = (
            round(handle.when() * MICROSECONDS_PER_SECOND)
            for handle in self._scheduled
            if not handle.cancelled()
        )
        return max(self.now_us, min([self._plan_us, *timers]))

    def idle(self, timeout: float | None) -> None:
        """Return to a ``run_due_now()`` caller once no timer is due now.

        Otherwise pass time as usual, up to the next timer. After ``finish()``,
        advance ``now_us`` without a PHY grant, or wait on wall time for I/O
        when no timer is pending.
        """
        if self._shutdown_time_us is not None:
            if timeout is None:
                select.select([self.io_fileno()], [], [])
            else:
                self._shutdown_time_us += self.idle_step_us(timeout)
            return
        if self._waiting is not None:
            deadline_us = (
                None
                if timeout is None
                else self.now_us + round(timeout * MICROSECONDS_PER_SECOND)
            )
            # A timer due now, after microsecond rounding, runs first.
            if deadline_us is None or deadline_us > self.now_us:
                self._waiting.set_result(deadline_us)
                self._waiting = None
                return
        super().idle(timeout)
