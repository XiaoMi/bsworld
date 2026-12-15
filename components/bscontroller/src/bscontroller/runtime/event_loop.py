# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The event loop of a Controller and the Host in its thread."""

from __future__ import annotations

import asyncio
import select

from bsclock import (
    DEFAULT_MAX_IDLE_STEP_US,
    AsyncioSimulationEventLoop,
    SimulationClock,
)

__all__ = ['ControllerEventLoop']


class ControllerEventLoop(AsyncioSimulationEventLoop):
    """An ``AsyncioSimulationEventLoop`` on a Controller's radio time.

    Like any ``AsyncioSimulationEventLoop``, the loop blocks for a PHY grant when
    nothing is ready. The radio's own PHY I/O blocks the thread too, so no
    simulation time passes while the PHY works.

    Before each TX, RX or wait, the radio awaits ``run_due_now()``: the work
    due then runs first, and the request ends or pauses at the next timer.
    Before a TX or RX starts, the radio passes time to each earlier timer
    itself and awaits it again there; at each pause, it awaits it again. That
    runs the work due then, such as the Host's, whose input reaches the
    Controller at once, and the radio checks right after it whether its role
    still wants the request.

    ``when_idle()`` marks the point at which ready work at the current tick
    has drained. ``next_work_us()`` gives the next action at that point.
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
        """At idle, the next idle waiter, timer, or Link Layer action."""
        if self.has_idle_waiters():
            return self.now_us
        deadline_us = self.next_deadline_us()
        if deadline_us is None:
            return max(self.now_us, self._plan_us)
        return max(self.now_us, min(self._plan_us, deadline_us))

    def _dispatch_idle_work(self) -> bool:
        """Let a pending PHY request proceed after idle waiters have run."""
        if super()._dispatch_idle_work():
            return True
        if self._shutdown_time_us is not None or self._waiting is None:
            return False
        self._waiting.set_result(self.next_deadline_us())
        self._waiting = None
        return True

    def idle(self, timeout_us: int | None) -> None:
        """Advance simulation time by up to the next timer.

        After ``finish()``, advance ``now_us`` without a PHY grant or wait for I/O
        when no timer is pending.
        """
        if self._shutdown_time_us is not None:
            if self.next_deadline_us() is None and timeout_us is None:
                select.select([self.io_fileno()], [], [])
            else:
                self._shutdown_time_us += self.idle_step_us(timeout_us)
            return
        super().idle(timeout_us)
