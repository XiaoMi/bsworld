# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""FIFO registration, descriptors, and blocking/async I/O for a PHY device."""

from __future__ import annotations

import asyncio
import errno
import os
import select
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path

from .protocol import (
    BSIM_CONNECT_RETRY_SECONDS,
    BSIM_CONNECT_TIMEOUT_SECONDS,
    BSIM_PROC_START_TIME_INDEX,
)


def device_prefix(sim_dir: Path, dev_id: int) -> Path:
    return sim_dir / f'2G4.d{dev_id}'


def device_lock_path(sim_dir: Path, dev_id: int) -> Path:
    return Path(f'{device_prefix(sim_dir, dev_id)}.lock')


async def _wait_for_fifo(fd: int, *, write: bool, deadline: float) -> None:
    """Wait on the running loop until `fd` is ready, or raise TimeoutError.

    Waits until `fd` is writable if `write` is true, or readable otherwise.
    `deadline` is an absolute `time.monotonic()` value, so the loop must run
    on wall time.
    """
    loop = asyncio.get_running_loop()
    ready = loop.create_future()

    def notify() -> None:
        if not ready.done():
            ready.set_result(None)

    register = loop.add_writer if write else loop.add_reader
    unregister = loop.remove_writer if write else loop.remove_reader
    register(fd, notify)
    try:
        async with asyncio.timeout(deadline - time.monotonic()):
            await ready
    except TimeoutError:
        raise TimeoutError('timed out waiting for BabbleSim PHY') from None
    finally:
        unregister(fd)


class FifoTransport:
    """FIFO file descriptors, registration lock, and I/O readiness for a device."""

    def __init__(self, sim_dir: Path, dev_id: int, *, blocking: bool = False):
        if dev_id < 0:
            raise ValueError('device id must be nonnegative')
        self.prefix = device_prefix(sim_dir, dev_id)
        self._lock_path = device_lock_path(sim_dir, dev_id)
        self.read_fd: int | None = None
        self.write_fd: int | None = None
        self.blocking = blocking
        self.partial_write = False
        self._resources = ExitStack()

    def connect(
        self,
        timeout: float = BSIM_CONNECT_TIMEOUT_SECONDS,
        *,
        stop: threading.Event | None = None,
    ) -> None:
        """Register the device and open its FIFOs, blocking on wall time.

        Raises TimeoutError if the PHY does not open the FIFOs within
        `timeout` wall-clock seconds, and InterruptedError once `stop` is set.
        """
        if self.write_fd is not None:
            return
        deadline = time.monotonic() + timeout
        try:
            self._register()
            while True:
                try:
                    if self.read_fd is None:
                        self.read_fd = self._open_fifo('.ptd', os.O_RDONLY)
                    self.write_fd = self._open_fifo('.dtp', os.O_WRONLY)
                    return
                except OSError as error:
                    if error.errno not in (errno.ENOENT, errno.ENXIO):
                        raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f'BabbleSim device did not connect: {self.prefix}'
                    )
                if stop is None:
                    time.sleep(BSIM_CONNECT_RETRY_SECONDS)
                elif stop.wait(BSIM_CONNECT_RETRY_SECONDS):
                    raise InterruptedError(
                        f'BabbleSim device connection stopped: {self.prefix}'
                    )
        except BaseException:
            self.close()
            raise

    def _register(self) -> None:
        self.prefix.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self._lock_path
        with lock_path.open('x') as lock:
            self._resources.callback(lock_path.unlink, missing_ok=True)
            start = (
                Path('/proc/self/stat')
                .read_text()
                .rsplit(')', 1)[1]
                .split()[BSIM_PROC_START_TIME_INDEX]
            )
            lock.write(f'{os.getpid()}\n{start}\n')

    def _open_fifo(self, suffix: str, flags: int) -> int:
        fd = os.open(f'{self.prefix}{suffix}', flags | os.O_NONBLOCK | os.O_CLOEXEC)
        self._resources.callback(os.close, fd)
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            raise RuntimeError(
                f'BabbleSim communication path is not a FIFO: {self.prefix}{suffix}'
            )
        return fd

    def _write_steps(
        self,
        fd: int,
        packet: bytes,
        *,
        on_progress: Callable[[], None] | None = None,
    ) -> Iterator[None]:
        """Write a whole packet, yielding once per blocked attempt."""
        while packet:
            try:
                written = os.write(fd, packet)
            except BlockingIOError:
                yield
                continue
            if written == 0:
                raise RuntimeError('BabbleSim request write made no progress')
            packet = packet[written:]
            self.partial_write = bool(packet)
            if on_progress is not None:
                on_progress()

    def _read_steps(self, fd: int, size: int, into: bytearray) -> Iterator[None]:
        """Fill `into` with `size` bytes, yielding once per blocked attempt."""
        while len(into) < size:
            try:
                chunk = os.read(fd, size - len(into))
            except BlockingIOError:
                yield
                continue
            if not chunk:
                raise RuntimeError('BabbleSim PHY disconnected')
            into.extend(chunk)

    def _wait_ready(
        self,
        fd: int,
        *,
        write: bool,
        deadline: float,
        stop: threading.Event | None = None,
    ) -> None:
        """Block the thread until the FIFO is ready, or raise.

        Raises TimeoutError once the monotonic `deadline` passes, and
        InterruptedError once `stop` is set.
        """
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            readable, writable, _ = select.select(
                [] if write else [fd],
                [fd] if write else [],
                [],
                remaining
                if stop is None
                else min(remaining, BSIM_CONNECT_RETRY_SECONDS),
            )
            if readable or writable:
                return
            if stop is not None and stop.is_set():
                raise InterruptedError(f'BabbleSim wait stopped: {self.prefix}')
            if time.monotonic() >= deadline:
                raise TimeoutError('timed out waiting for BabbleSim PHY')

    async def _ready(self, fd: int, *, write: bool, deadline: float) -> None:
        if self.blocking:
            self._wait_ready(fd, write=write, deadline=deadline)
        else:
            await _wait_for_fifo(fd, write=write, deadline=deadline)

    async def write(
        self,
        packet: bytes,
        *,
        deadline: float,
        on_progress: Callable[[], None] | None = None,
    ) -> None:
        if self.write_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        for _ in self._write_steps(self.write_fd, packet, on_progress=on_progress):
            await self._ready(self.write_fd, write=True, deadline=deadline)

    async def read(self, size: int, *, deadline: float) -> bytes:
        if self.read_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        packet = bytearray()
        for _ in self._read_steps(self.read_fd, size, packet):
            await self._ready(self.read_fd, write=False, deadline=deadline)
        return bytes(packet)

    def write_sync(
        self,
        packet: bytes,
        *,
        deadline: float,
        stop: threading.Event | None = None,
        on_progress: Callable[[], None] | None = None,
    ) -> None:
        if self.write_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        for _ in self._write_steps(self.write_fd, packet, on_progress=on_progress):
            self._wait_ready(self.write_fd, write=True, deadline=deadline, stop=stop)

    def read_sync(
        self,
        size: int,
        *,
        deadline: float,
        stop: threading.Event | None = None,
    ) -> bytes:
        if self.read_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        packet = bytearray()
        for _ in self._read_steps(self.read_fd, size, packet):
            self._wait_ready(self.read_fd, write=False, deadline=deadline, stop=stop)
        return bytes(packet)

    def close(self, *, disconnect_packet: bytes | None = None) -> None:
        """Close the FIFOs and release the registration lock."""
        # With a partial message, EOF is safer than appending a header to its payload.
        if (
            disconnect_packet is not None
            and self.write_fd is not None
            and not self.partial_write
        ):
            try:
                os.write(self.write_fd, disconnect_packet)
            except OSError:
                pass
        self.read_fd = self.write_fd = None
        self.partial_write = False
        self._resources.close()
