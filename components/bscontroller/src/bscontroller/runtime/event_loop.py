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

    Before each TX, RX or wait, the radio awaits ``run_due_before_us()`` with
    the request's start: the work due before it runs first, and the request
    ends or pauses at the next timer. At each pause, the radio awaits it again
    with the pause's time, for the work due then, such as the Host's, whose
    input reaches the Controller at once.
    """

    def __init__(
        self, clock: SimulationClock, max_idle_step_us: int = DEFAULT_MAX_IDLE_STEP_US
    ):
        # The time the waiting caller runs the work due before, and the future
        # that receives the next timer's deadline.
        self._waiting: tuple[int, asyncio.Future[int | None]] | None = None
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

    async def run_due_before_us(self, time_us: int) -> int | None:
        """Run the work due before ``time_us``; return the next timer's deadline.

        Returns once nothing is ready before ``time_us``, with the next timer's
        deadline, or None without a timer. A PHY request starting at
        ``time_us`` then ends or pauses at that deadline: a timer due at
        ``time_us`` itself runs at its first pause. A timer due at the current
        time runs before this returns.
        """
        if self._waiting is not None:
            raise RuntimeError('a Controller can have only one pending PHY request')
        deadline = self.create_future()
        waiting = self._waiting = (time_us, deadline)
        try:
            return await deadline
        finally:
            if self._waiting is waiting:
                self._waiting = None

    def idle(self, timeout: float | None) -> None:
        """Return to a ``run_due_before_us()`` caller once no timer is due
        before its time.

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
            time_us, deadline = self._waiting
            deadline_us = (
                None
                if timeout is None
                else self.now_us + round(timeout * MICROSECONDS_PER_SECOND)
            )
            # A timer due now, after microsecond rounding, runs first.
            if deadline_us is None or (
                deadline_us > self.now_us and deadline_us >= time_us
            ):
                self._waiting = None
                deadline.set_result(deadline_us)
                return
        super().idle(timeout)
