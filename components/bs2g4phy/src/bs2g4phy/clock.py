# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""A simulation clock driven by BabbleSim WAIT grants."""

from __future__ import annotations

from .device import PhyConnection
from .protocol import (
    BSIM_CONNECT_TIMEOUT_SECONDS,
    BSIM_IO_TIMEOUT_SECONDS,
    NEVER,
)


class BabbleSimClock:
    """A PHY participant that obtains time grants without radio I/O.

    Uses a dedicated PhyConnection. `now_us` starts at 0. `step_timeout` is
    the wall-clock watchdog in seconds for each grant. PhySimulation.add_clock()
    creates and manages one; for a caller-managed PHY, call connect(), then
    synchronize() before binding the clock to a scheduler, and close() after
    unbinding it.
    """

    def __init__(
        self, connection: PhyConnection, step_timeout: float = BSIM_IO_TIMEOUT_SECONDS
    ):
        self.connection = connection
        self.now_us = 0
        self.step_timeout = step_timeout

    async def connect(self, timeout: float = BSIM_CONNECT_TIMEOUT_SECONDS) -> None:
        """Connect the dedicated participant."""
        await self.connection.connect(timeout)

    async def synchronize(self) -> None:
        """Obtain the initial grant while other participants can still run."""
        await self.connection.wait(0, timeout=self.step_timeout)

    def close(self) -> None:
        """Release the connection after the scheduler is unbound."""
        self.connection.close()

    def advance_to_us(self, target_us: int) -> int:
        """Block for a grant at `target_us`, update `now_us`, and return it.

        The target must be nondecreasing and below NEVER.
        """
        if not self.now_us <= target_us < NEVER:
            raise ValueError('clock target must be a finite, nondecreasing uint64 time')
        self.connection.wait_sync(target_us, self.step_timeout)
        self.now_us = target_us
        return target_us
