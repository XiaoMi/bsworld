# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller-specific PHY admission and interruptible FIFO I/O."""

from __future__ import annotations

import asyncio
import select
import socket
import time
from threading import Event

from bsclock import DEFAULT_MAX_STEP_US, SimulationClock, SimulationEventLoop

__all__ = [
    'ControllerEventLoop',
    'DEFAULT_MAX_STEP_US',
    'SimulationClock',
    'SimulationEventLoop',
]


class ControllerEventLoop(SimulationEventLoop):
    """One Controller's discrete clock, idle request gate and interruptible PHY I/O."""

    def __init__(self, max_step_us: int = DEFAULT_MAX_STEP_US):
        self._pending_request: tuple[int, asyncio.Future[int | None]] | None = None
        super().__init__(max_step_us, on_idle=self._admit_phy_request)
        self._interrupt_read, self._interrupt_write = socket.socketpair()
        self._interrupt_read.setblocking(False)
        self._interrupt_write.setblocking(False)
        self.interrupted = Event()

    def _admit_phy_request(self, deadline_us: int | None) -> bool:
        if self._pending_request is None:
            return False
        start_us, admitted = self._pending_request
        if deadline_us is not None and deadline_us < start_us:
            return False
        self._pending_request = None
        admitted.set_result(deadline_us)
        return True

    async def before_phy_request(self, start_us: int = 0) -> int | None:
        if self.interrupted.is_set():
            raise asyncio.CancelledError
        if self._pending_request is not None:
            raise RuntimeError('a Controller can have only one pending PHY request')
        admitted = self.create_future()
        pending = (start_us, admitted)
        self._pending_request = pending
        try:
            return await admitted
        finally:
            if self._pending_request is pending:
                self._pending_request = None

    def wait_for_phy_io(self, fd: int, *, write: bool, deadline: float) -> None:
        if self.interrupted.is_set():
            raise asyncio.CancelledError
        readable, writable, _ = select.select(
            [self._interrupt_read] if write else [self._interrupt_read, fd],
            [fd] if write else [],
            [],
            max(0, deadline - time.monotonic()),
        )
        if self._interrupt_read in readable:
            raise asyncio.CancelledError
        if not (fd in readable or fd in writable):
            raise TimeoutError('timed out waiting for BabbleSim PHY')

    def interrupt(self) -> None:
        """Wake a blocked PHY transaction without running Controller callbacks."""
        self.interrupted.set()
        try:
            self._interrupt_write.send(b'!')
        except OSError:
            # Closing a worker can race the owner's final loop.close().
            pass

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._interrupt_read.close()
            self._interrupt_write.close()
