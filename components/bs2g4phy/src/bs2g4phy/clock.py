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
    """A PHY participant that obtains time grants without radio I/O."""

    def __init__(
        self, connection: PhyConnection, step_timeout: float = BSIM_IO_TIMEOUT_SECONDS
    ):
        self.connection = connection
        self.now_us = 0
        self.step_timeout = step_timeout

    async def connect(self, timeout: float = BSIM_CONNECT_TIMEOUT_SECONDS) -> None:
        await self.connection.connect(timeout)

    async def synchronize(self) -> None:
        """Obtain the initial grant while other participants can still run."""
        await self.connection.wait(0, timeout=self.step_timeout)

    def close(self) -> None:
        self.connection.close()

    def advance_to_us(self, target_us: int) -> int:
        if not self.now_us <= target_us < NEVER:
            raise ValueError('clock target must be a finite, nondecreasing uint64 time')
        self.connection.wait_sync(target_us, self.step_timeout)
        self.now_us = target_us
        return target_us
