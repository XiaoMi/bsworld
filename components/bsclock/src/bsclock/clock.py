# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The clock interface used to drive simulation time."""

from typing import Protocol

MICROSECONDS_PER_SECOND = 1_000_000


class SimulationClock(Protocol):
    """A clock with integer microsecond timestamps and advance targets."""

    @property
    def now_us(self) -> int:
        """Current absolute time; the loop's `now_us` reads it."""
        ...

    def advance_to_us(self, target_us: int) -> int:
        """Advance to `target_us`, update `now_us`, and return the granted time.

        The result must be greater than the time before the call, or the loop
        raises RuntimeError. Implementations may block while waiting.
        """
        ...
