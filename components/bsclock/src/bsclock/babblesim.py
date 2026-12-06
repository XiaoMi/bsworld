# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Simulation time from a BabbleSim PHY, for a ``SimulationEventLoop``."""

from __future__ import annotations

from bs2g4phy import (
    BSIM_CONNECT_TIMEOUT_SECONDS,
    BSIM_IO_TIMEOUT_SECONDS,
    NEVER,
    PhyEndpoint,
)


class BabbleSimClock:
    """A BabbleSim PHY participant that only waits, as a ``SimulationClock``.

    Reserve its ``endpoint`` with ``simulation.add_device()`` before the PHY
    starts. Inside the simulation, ``connect()`` it, start the other
    participants, wait for their registration with ``simulation.synchronize()``,
    then take the first grant with ``synchronize()``. Run a
    ``SimulationEventLoop`` on the clock, and ``close()`` it once that loop has
    stopped: the PHY waits for every participant that is still connected.

    Each grant blocks the calling thread on wall time, for at most
    ``step_timeout_seconds``. ``now_us`` starts at 0.
    """

    def __init__(
        self,
        endpoint: PhyEndpoint,
        step_timeout_seconds: float = BSIM_IO_TIMEOUT_SECONDS,
    ):
        self.dev_id = endpoint.dev_id
        self.connection = endpoint.connection()
        self.now_us = 0
        self.step_timeout_seconds = step_timeout_seconds

    def connect(self, timeout: float = BSIM_CONNECT_TIMEOUT_SECONDS) -> None:
        """Join the running PHY, blocking on wall time for up to ``timeout``."""
        self.connection.connect(timeout)

    def synchronize(self) -> None:
        """Block for a grant at the current time, initially zero."""
        self.connection.wait_sync(self.now_us, self.step_timeout_seconds)

    def advance_to_us(self, target_us: int) -> int:
        """Block for a grant at ``target_us``, update ``now_us``, and return it.

        The target must be nondecreasing and below NEVER.
        """
        if not self.now_us <= target_us < NEVER:
            raise ValueError('clock target must be a finite, nondecreasing uint64 time')
        self.connection.wait_sync(target_us, self.step_timeout_seconds)
        self.now_us = target_us
        return target_us

    def close(self) -> None:
        """Leave the simulation, so the PHY no longer waits for this clock."""
        self.connection.close()
