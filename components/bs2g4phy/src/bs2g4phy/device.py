# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BabbleSim FIFO endpoints and timed radio transactions."""

from __future__ import annotations

import asyncio
import errno
import os
import pwd
import select
import stat
import time
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Protocol

from .protocol import (
    BSIM_CONNECT_RETRY_SECONDS,
    BSIM_CONNECT_TIMEOUT_SECONDS,
    BSIM_FREQUENCY_BASE_MHZ,
    BSIM_FREQUENCY_SCALE,
    BSIM_IO_TIMEOUT_SECONDS,
    BSIM_POWER_SCALE,
    BSIM_PROC_START_TIME_INDEX,
    BSIM_RSSI_SCALE,
    BSIM_RX_ERROR_THRESHOLD_MAX,
    BSIM_RX_FORCED_DURATION_FOLLOW_TX,
    BSIM_RX_SYNC_THRESHOLD,
    DISCONNECT,
    HEADER,
    NEVER,
    RX,
    RX_ADDRESS,
    RX_CONTINUE,
    RX_DONE,
    RX_END,
    RX_REQUEST,
    RX_STOP,
    RX_V2,
    RX_V2_ADDRESS,
    RX_V2_CONTINUE,
    RX_V2_DONE,
    RX_V2_END,
    RX_V2_REQUEST,
    TIME,
    TX,
    TX_END,
    TX_REQUEST,
    TX_V2,
    TX_V2_REQUEST,
    WAIT,
    WAIT_END,
    RxStatus,
)


class Reception(NamedTuple):
    """PHY response and any frame bytes delivered during address detection.

    `packet` holds the bytes read when the address was acquired, so it can be
    nonempty even when the PHY reports no frame. Use it only when `has_frame`
    is true.
    """

    packet: bytes
    size: int
    status: int
    address_us: int
    last_us: int
    rssi_dbm: float

    @property
    def has_frame(self) -> bool:
        # A failed CRC can include the frame when the PHY uses -crcerr_data.
        return self.size > 0 and self.status in (RxStatus.OK, RxStatus.CRC_ERROR)

    @property
    def crc_ok(self) -> bool:
        return self.status == RxStatus.OK


def frequency_offset(frequency_mhz: float) -> int:
    """Encode the carrier frequency as a Q8 offset from 2400 MHz."""
    return round((frequency_mhz - BSIM_FREQUENCY_BASE_MHZ) * BSIM_FREQUENCY_SCALE)


class PhyRequestGate(Protocol):
    """Integrate PHY requests with a participant's scheduler.

    Assign an implementation to `PhyConnection.request_gate` to control when
    requests are admitted and how admitted I/O waits.
    """

    async def before_phy_request(self, start_us: int) -> int | None:
        """Admit the request and return the next simulation deadline, if any.

        Runs before any FIFO access. Return the next software timer deadline in
        absolute simulation microseconds, or None. `request()` yields this
        value and `wait()` caps its target at it.
        """
        ...

    def wait_for_phy_io(self, fd: int, *, write: bool, deadline: float) -> None:
        """Wait for FIFO readiness until the monotonic deadline, or raise.

        Runs during admitted I/O and blocking waits. Wait until `fd` is
        writable if `write` is true, or readable otherwise. `deadline` is an
        absolute `time.monotonic()` value in seconds; raise TimeoutError when
        it passes. Block without dispatching scheduler callbacks so the
        admitted transaction keeps its turn.
        """
        ...


def _device_prefix(sim_dir: Path, dev_id: int, phy_id: str) -> Path:
    return sim_dir / f'{phy_id}.d{dev_id}'


def device_lock_path(sim_dir: Path, dev_id: int, phy_id: str = '2G4') -> Path:
    return Path(f'{_device_prefix(sim_dir, dev_id, phy_id)}.lock')


class PhyConnection:
    """One device's FIFO descriptors and native registration lock.

    `sim_dir` is the simulation state directory and `dev_id` a nonnegative
    device ID. `phy_id` is the PHY name used to form the FIFO and lock paths
    `<sim_dir>/<phy_id>.d<dev_id>.{ptd,dtp,lock}`; `prefix` holds that base
    path. `read_fd` and `write_fd` are the connection-owned descriptors, or
    None when closed. A connection allows one pending request at a time.
    """

    def __init__(self, sim_dir: Path, dev_id: int, phy_id: str = '2G4'):
        if dev_id < 0:
            raise ValueError('device id must be nonnegative')
        self.prefix = _device_prefix(sim_dir, dev_id, phy_id)
        self._lock_path = device_lock_path(sim_dir, dev_id, phy_id)
        self.read_fd: int | None = None
        self.write_fd: int | None = None
        self._resources = ExitStack()
        self._busy = False
        self._request_started = False
        self._partial_write = False
        self.request_gate: PhyRequestGate | None = None
        self._io_deadline = 0.0

    async def connect(self, timeout: float = BSIM_CONNECT_TIMEOUT_SECONDS) -> None:
        """Register the device and open its FIFOs.

        Raises TimeoutError if the PHY does not open the FIFOs within
        `timeout` wall-clock seconds.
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
                await asyncio.sleep(BSIM_CONNECT_RETRY_SECONDS)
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

    def _write_steps(self, fd: int, packet: bytes):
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
            self._partial_write = bool(packet)
            if self._busy:
                self._request_started = True

    def _read_steps(self, fd: int, size: int, into: bytearray):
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

    def _wait_ready(self, fd: int, *, write: bool, deadline: float) -> None:
        """Block the calling thread until the FIFO is ready or the watchdog fires."""
        if self.request_gate is not None:
            self.request_gate.wait_for_phy_io(fd, write=write, deadline=deadline)
            return
        readable, writable, _ = select.select(
            [] if write else [fd],
            [fd] if write else [],
            [],
            max(0, deadline - time.monotonic()),
        )
        if not readable and not writable:
            raise TimeoutError('timed out waiting for BabbleSim PHY')

    async def _ready(self, fd: int, *, write: bool = False) -> None:
        if self.request_gate is not None and self._busy:
            self._wait_ready(fd, write=write, deadline=self._io_deadline)
            return
        loop = asyncio.get_running_loop()
        ready = loop.create_future()

        def notify() -> None:
            if not ready.done():
                ready.set_result(None)

        register = loop.add_writer if write else loop.add_reader
        unregister = loop.remove_writer if write else loop.remove_reader
        register(fd, notify)
        try:
            timeout = (
                self._io_deadline - time.monotonic()
                if self._busy
                else BSIM_IO_TIMEOUT_SECONDS
            )
            async with asyncio.timeout(timeout):
                await ready
        except TimeoutError:
            raise TimeoutError('timed out waiting for BabbleSim PHY') from None
        finally:
            unregister(fd)

    async def send(self, packet: bytes) -> None:
        """Write encoded command or payload bytes inside `request()`.

        Extensions that implement a native PHY command use `send()`,
        `receive()` and `response()`, and consume the complete reply before
        leaving the request block.
        """
        if self.write_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        for _ in self._write_steps(self.write_fd, packet):
            await self._ready(self.write_fd, write=True)

    async def receive(self, size: int) -> bytes:
        """Read exactly `size` bytes; raise RuntimeError if the PHY disconnects."""
        if self.read_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        packet = bytearray()
        for _ in self._read_steps(self.read_fd, size, packet):
            await self._ready(self.read_fd)
        return bytes(packet)

    async def response(self, expected: int) -> None:
        """Read one response header and check its message code.

        Raises RuntimeError on disconnect or an unexpected code.
        """
        header = HEADER.unpack(await self.receive(HEADER.size))[0]
        if header == DISCONNECT:
            raise RuntimeError('BabbleSim PHY disconnected')
        if header != expected:
            raise RuntimeError(
                f'unexpected BabbleSim response: {header:#x}, expected {expected:#x}'
            )

    async def wait(
        self, target_us: int, *, timeout: float = BSIM_IO_TIMEOUT_SECONDS
    ) -> int:
        """Request a time grant at an absolute timestamp.

        Returns the granted target, capped at the gate's deadline when one is
        present. Call outside `request()`; this method makes its own request.
        """
        async with self.request(timeout=timeout) as limit:
            if limit is not None:
                target_us = min(target_us, limit)
            await self.send(HEADER.pack(WAIT) + TIME.pack(target_us))
            await self.response(WAIT_END)
            return target_us

    def wait_sync(
        self, target_us: int, timeout: float = BSIM_IO_TIMEOUT_SECONDS
    ) -> None:
        """Block the owning loop until this endpoint receives its WAIT_END.

        The PHY grants exactly `target_us`. A scheduler uses this to advance a
        bound clock. Call outside `request()`. Any failure closes the
        connection, because a late reply could not be matched to a new request.
        """
        if self.read_fd is None or self.write_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        self._begin_request()
        deadline = time.monotonic() + timeout

        def drive(steps, fd: int, *, write: bool) -> None:
            for _ in steps:
                self._wait_ready(fd, write=write, deadline=deadline)

        try:
            request = HEADER.pack(WAIT) + TIME.pack(target_us)
            drive(self._write_steps(self.write_fd, request), self.write_fd, write=True)
            response = bytearray()
            drive(
                self._read_steps(self.read_fd, HEADER.size, response),
                self.read_fd,
                write=False,
            )
            header = HEADER.unpack(response)[0]
            if header == DISCONNECT:
                raise RuntimeError('BabbleSim PHY disconnected')
            if header != WAIT_END:
                raise RuntimeError(f'unexpected BabbleSim WAIT response: {header:#x}')
        except BaseException:
            # A late ACK cannot be matched to a new request after this failure.
            self.close()
            raise
        finally:
            self._busy = False

    def _begin_request(self) -> None:
        if self._busy:
            raise RuntimeError('a BabbleSim device can have only one pending request')
        self._busy = True
        self._request_started = False

    @asynccontextmanager
    async def request(
        self, start_us: int = 0, *, timeout: float = BSIM_IO_TIMEOUT_SECONDS
    ) -> AsyncIterator[int | None]:
        """Admit a PHY request and yield the scheduler's optional time limit.

        Use as `async with connection.request(start_us) as limit:` around one
        transaction's frame operations. `start_us` is the earliest simulation
        time at which the gate should admit the work. `timeout` is an I/O
        watchdog in wall-clock seconds that starts on admission. Without a
        `request_gate`, the event loop must run on wall time. An exception or
        cancellation after the request reaches the FIFO closes the connection.
        """
        if self._busy:
            raise RuntimeError('a BabbleSim device can have only one pending request')
        if self.write_fd is None:
            raise RuntimeError('BabbleSim device is not connected')
        limit = (
            await self.request_gate.before_phy_request(start_us)
            if self.request_gate is not None
            else None
        )
        # The loop may need to issue a synchronous WAIT while admission is pending.
        self._begin_request()
        try:
            self._io_deadline = time.monotonic() + timeout
            yield limit
        except BaseException as error:
            # The PHY may still owe a response to a request that reached the FIFO.
            if self._request_started:
                try:
                    self.close()
                except Exception as cleanup_error:
                    error.add_note(
                        f'BabbleSim connection cleanup failed: {cleanup_error}'
                    )
            raise
        finally:
            self._busy = False

    async def transmit_frame(
        self,
        packet: bytes,
        *,
        start_us: int,
        end_us: int,
        address: int,
        modulation: int,
        frequency_mhz: float,
        power_dbm: float,
        coding: int | None = None,
    ) -> int:
        """Send a frame within an admitted request and return its last PHY tick."""
        frequency = frequency_offset(frequency_mhz)
        power = round(power_dbm * BSIM_POWER_SCALE)
        last_us = end_us - 1
        if coding is None:
            code = TX_REQUEST
            request = TX.pack(
                start_us,
                last_us,
                NEVER,
                NEVER,
                address,
                modulation,
                frequency,
                power,
                len(packet),
            )
        else:
            code = TX_V2_REQUEST
            request = TX_V2.pack(
                start_us,
                last_us,
                start_us,
                last_us,
                address,
                NEVER,
                NEVER,
                modulation,
                frequency,
                power,
                coding,
                len(packet),
            )
        await self.send(HEADER.pack(code) + request + packet)
        await self.response(TX_END)
        return TIME.unpack(await self.receive(TIME.size))[0]

    async def receive_frame(
        self,
        *,
        start_us: int,
        until_us: int,
        deadline_us: int,
        address: int,
        modulation: int,
        frequency_mhz: float,
        sync_us: int,
        header_us: int,
        bitrate: int,
        packet_size: tuple[int, int],
        on_address: Callable[[int], None],
    ) -> Reception:
        """Receive a v1 frame or return its address response if rejected by size.

        `packet_size` is an inclusive (minimum, maximum) byte range. A frame
        outside it returns status IN_PROGRESS with an empty `packet` and leaves
        the connection ready. `on_address` is called synchronously with the
        address timestamp when the address matches.
        """
        request = RX.pack(
            start_us,
            until_us - start_us,
            address,
            modulation,
            frequency_offset(frequency_mhz),
            0,
            BSIM_RX_SYNC_THRESHOLD,
            0,
            sync_us,
            header_us,
            bitrate,
            deadline_us,
            NEVER,
        )
        await self.send(HEADER.pack(RX_REQUEST) + request)
        header = HEADER.unpack(await self.receive(HEADER.size))[0]
        if header not in (RX_ADDRESS, RX_END):
            raise RuntimeError(f'unexpected BabbleSim RX response: {header:#x}')
        packet = b''
        response = await self.receive(RX_DONE.size)
        if header == RX_ADDRESS:
            _, size, _, address_end_us, _ = RX_DONE.unpack(response)
            on_address(address_end_us)
            packet = await self.receive(size)
            if packet_size[0] <= size <= packet_size[1]:
                await self.send(HEADER.pack(RX_CONTINUE))
                await self.response(RX_END)
                response = await self.receive(RX_DONE.size)
            else:
                # RXSTOP ends the exchange without a further PHY response.
                await self.send(HEADER.pack(RX_STOP))
                packet = b''
        status, size, address_us, last_us, rssi = RX_DONE.unpack(response)
        return Reception(
            packet, size, status, address_us, last_us, rssi / BSIM_RSSI_SCALE
        )

    async def receive_frame_v2(
        self,
        *,
        start_us: int,
        until_us: int,
        deadline_us: int,
        address: int,
        modulation: int,
        frequency_mhz: float,
        sync_us: int,
        header_us: int,
        bitrate: int,
        coding: int,
        prelocked: bool,
        max_packet_size: int,
    ) -> Reception:
        """Receive a v2 frame, optionally inheriting the previous transmitter lock.

        Accepts frames of 1 through `max_packet_size` bytes; other sizes are
        stopped and return the address response with an empty `packet`. With
        `prelocked`, the PHY continues with the transmitter locked by the
        previous reception and ignores `address` and `until_us`.
        """
        request = RX_V2.pack(
            start_us,
            deadline_us,
            NEVER,
            1 if prelocked else until_us - start_us,
            BSIM_RX_FORCED_DURATION_FOLLOW_TX,
            bitrate,
            modulation,
            frequency_offset(frequency_mhz),
            0,
            coding,
            sync_us,
            header_us,
            0,
            BSIM_RX_ERROR_THRESHOLD_MAX if prelocked else BSIM_RX_SYNC_THRESHOLD,
            0 if prelocked else BSIM_RX_ERROR_THRESHOLD_MAX,
            int(prelocked),
            0,
            int(not prelocked),
        )
        await self.send(
            HEADER.pack(RX_V2_REQUEST)
            + request
            + (b'' if prelocked else TIME.pack(address))
        )
        header = HEADER.unpack(await self.receive(HEADER.size))[0]
        if header not in (RX_V2_ADDRESS, RX_V2_END):
            raise RuntimeError(f'unexpected BabbleSim Coded response: {header:#x}')
        packet = b''
        response = await self.receive(RX_V2_DONE.size)
        if header == RX_V2_ADDRESS:
            *_, size = RX_V2_DONE.unpack(response)
            packet = await self.receive(size)
            if 1 <= size <= max_packet_size:
                await self.send(
                    HEADER.pack(RX_V2_CONTINUE)
                    + TIME.pack(deadline_us)
                    + TIME.pack(NEVER)
                )
                await self.response(RX_V2_END)
                response = await self.receive(RX_V2_DONE.size)
            else:
                await self.send(HEADER.pack(RX_STOP))
                packet = b''
        address_us, last_us, _, _, rssi, status, size = RX_V2_DONE.unpack(response)
        return Reception(
            packet, size, status, address_us, last_us, rssi / BSIM_RSSI_SCALE
        )

    def close(self) -> None:
        """Close the FIFOs and release the registration lock."""
        # With a partial message, EOF is safer than appending a header to its payload.
        if self.write_fd is not None and not self._partial_write:
            try:
                os.write(self.write_fd, HEADER.pack(DISCONNECT))
            except OSError:
                pass
        self.read_fd = self.write_fd = None
        self._partial_write = False
        self._resources.close()


@dataclass(frozen=True)
class PhyEndpoint:
    """The address of a participant allocated by a PHY simulation."""

    dev_id: int
    state_dir: Path

    def connection(self) -> PhyConnection:
        """Create the participant's transport in its owning loop or thread."""
        return PhyConnection(self.state_dir, self.dev_id)


def simulation_root() -> Path:
    """Resolve BabbleSim's native /tmp/bs_<user> state root for this account."""
    uid = os.geteuid()
    try:
        username = pwd.getpwuid(uid).pw_name
    except KeyError:
        username = os.environ.get('LOGNAME', os.environ.get('USER', str(uid)))
    return Path('/tmp') / f'bs_{username}'


def simulation_directory(sim_id: str, *, root: Path | None = None) -> Path:
    """Return the state directory for `sim_id` under `root` or the native root.

    `root` changes only the returned path; the native PHY always uses
    `simulation_root()`.
    """
    if not sim_id or Path(sim_id).name != sim_id or sim_id in ('.', '..'):
        raise ValueError('simulation id must be a nonempty path component')
    return (simulation_root() if root is None else root) / sim_id
