# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The calendar side of UML's time-travel protocol for a single guest."""

from __future__ import annotations

import logging
import os
import select
import socket
import struct
import time
from collections.abc import Callable, Collection
from datetime import datetime, timedelta, timezone
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import asyncio

# Wall-clock time a guest may take to connect or yield.
UML_TIMEOUT = 60.0

_log = logging.getLogger(__name__)

# op, seq, time in nanoseconds, in the host's byte order.
_MESSAGE = struct.Struct("=IIQ")
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND = timedelta(microseconds=1)
# UML interprets the wall-clock nanoseconds as a signed 64-bit value.
_MAX_WALL_CLOCK_NS = (1 << 63) - 1


class _Op(IntEnum):
    ACK = 0
    START = 1
    REQUEST = 2
    WAIT = 3
    GET = 4
    UPDATE = 5
    RUN = 6
    FREE_UNTIL = 7
    GET_TOD = 8
    BROADCAST = 9


class GuestDevices(Protocol):
    """The host side of a guest's devices, such as vhost-user backends.

    While the guest runs, the event loop is blocked, so the calendar services
    `transport_read_fds` and `write_fds` itself. List there only what the
    guest may block on, such as vhost-user sockets or its output pipe; input
    from outside, such as a peer's socket, belongs in `read_fds` only, so it
    reaches the guest when it next waits instead of during its free run. While
    the guest waits, the calendar watches `read_fds` and `write_fds` in the
    event loop. While it is held at an UPDATE, nothing services them. Use
    `has_input` reports queued data for the guest, and `deliver_input()`
    publishes it to a waiting guest. A device that has completed a request
    reports `has_notifications`. The calendar calls
    `flush_notifications()` when the guest can take the interrupt and services
    only `notification_fds` while `notifications_pending`.
    """

    @property
    def transport_read_fds(self) -> Collection[int]: ...

    @property
    def read_fds(self) -> Collection[int]: ...

    @property
    def write_fds(self) -> Collection[int]: ...

    @property
    def notification_fds(self) -> Collection[int]: ...

    @property
    def has_input(self) -> bool: ...

    @property
    def has_notifications(self) -> bool: ...

    @property
    def notifications_pending(self) -> bool: ...

    def service(self, readable: Collection[int], writable: Collection[int]) -> None:
        """Handle transport and guest output without publishing input to it."""
        ...

    def deliver_input(self) -> None:
        """Publish input queued for the guest."""
        ...

    def flush_notifications(self) -> None:
        """Send the guest the interrupts for completed requests."""
        ...


class TimeTravelCalendar:
    """The calendar side of UML's time-travel protocol for one guest.

    `wall_clock_start` gives the guest's wall-clock time at simulation time
    zero and defaults to the Unix epoch. Supply a datetime with a UTC offset
    and a nonnegative signed 64-bit Unix timestamp in nanoseconds.

    The guest asks to run at `request_ns`; the caller decides when, and calls
    `resume()`. RUN carries the requested time. FREE_UNTIL lets the guest
    handle its own events before a limit the caller chooses, without reporting
    each one. The event loop holds still until the guest yields.

    The guest reports its time with UPDATE before it notifies a device. The
    calendar holds the guest there and returns that time, so the caller can
    let simulation time reach it first; `proceed()` then lets the guest go on,
    with a new limit.

    The calendar services the guest's devices while it runs. A device
    interrupt for a waiting guest makes `next_ns` due. The caller services
    guest output and delivers input before granting the guest a turn.
    """

    def __init__(
        self,
        path: Path,
        *,
        on_failure: Callable[[Exception], None] | None = None,
        wall_clock_start: datetime = _UNIX_EPOCH,
    ) -> None:
        if wall_clock_start.utcoffset() is None:
            raise ValueError("UML wall_clock_start needs a UTC offset")
        wall_clock_start_ns = (wall_clock_start - _UNIX_EPOCH) // _MICROSECOND * 1000
        if not 0 <= wall_clock_start_ns <= _MAX_WALL_CLOCK_NS:
            raise ValueError("UML wall_clock_start is outside the supported date range")
        self._wall_clock_start_ns = wall_clock_start_ns
        self.path = path
        self._on_failure = on_failure
        self._server: socket.socket | None = None
        self._conn: socket.socket | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._now_ns: Callable[[], int] = lambda: 0
        self._on_ready: Callable[[], None] | None = None
        self._devices: GuestDevices | None = None
        self._waiting = False
        self._readers: set[int] = set()
        self._writers: set[int] = set()
        self._frame = bytearray()
        self._used = False
        self._closed = False
        # Last time granted by the calendar, in nanoseconds.
        self._guest_ns = 0
        self._request_ns: int | None = None
        # The guest may have run up to, but not including, this time unseen.
        self._free_until_ns: int | None = None
        self._seq = 0
        # The sequence number of the UPDATE the guest is held at, or None.
        self._update_seq: int | None = None

    def listen(self) -> None:
        """Open the socket the guest connects to while it boots.

        Each ``TimeTravelCalendar`` is single-use; create a new instance for
        another guest session.
        """
        if self._used or self._closed:
            raise RuntimeError("time-travel calendar is single-use")
        if self._server is not None:
            raise RuntimeError("time-travel calendar is already listening")
        self.path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(str(self.path))
            server.listen(1)
        except BaseException:
            server.close()
            raise
        self._server = server

    def connect(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        now_ns: Callable[[], int],
        alive: Callable[[], bool],
        devices: GuestDevices | None = None,
        on_ready: Callable[[], None] | None = None,
    ) -> None:
        """Accept the booting guest and run it until it first waits.

        now_ns returns the current simulation time. alive reports whether the
        guest process still runs, so a guest that exits during boot fails at
        once instead of at the timeout. devices are serviced while the guest
        runs and watched in loop while it waits. on_ready reports device I/O
        or newly queued input while the guest waits. The watches are rearmed
        when the caller delivers guest input.
        Simulation time stands still until the guest waits, so it starts at
        the instant its process was launched, however long the boot takes.
        If `connect()` raises after the guest connects, stop the guest process
        before calling `close()`, as closing the socket while UML runs causes
        a guest kernel panic.
        """
        if self._used or self._closed:
            raise RuntimeError("time-travel calendar is single-use")
        if self._server is None:
            raise RuntimeError("time-travel calendar is not listening")
        self._used = True
        self._loop = loop
        self._now_ns = now_ns
        self._on_ready = on_ready
        self._devices = devices
        self._guest_ns = now_ns()
        deadline = time.monotonic() + UML_TIMEOUT
        while not select.select([self._server], [], [], 0.1)[0]:
            if not alive():
                raise RuntimeError("UML guest exited before it connected")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"UML guest did not connect to {self.path}")
        self._conn, _ = self._server.accept()
        self._conn.settimeout(UML_TIMEOUT)
        self._server.close()
        self._server = None
        self.path.unlink(missing_ok=True)
        self._serve(time.monotonic() + UML_TIMEOUT, hold=False)
        loop.add_reader(self._conn, self._on_readable)

    def close(self) -> None:
        """Disconnect the guest. Afterwards it has no request and is never due."""
        self._closed = True
        loop = self._loop
        if loop is not None:
            if not loop.is_closed():
                for fd in self._readers:
                    loop.remove_reader(fd)
                for fd in self._writers:
                    loop.remove_writer(fd)
                if self._conn is not None:
                    loop.remove_reader(self._conn)
            self._readers.clear()
            self._writers.clear()
            self._loop = None
        self._devices = None
        self._waiting = False
        self._request_ns = None
        self._free_until_ns = None
        self._update_seq = None
        self._frame.clear()
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        if self._server is not None:
            self._server.close()
            self._server = None
            self.path.unlink(missing_ok=True)

    @property
    def request_ns(self) -> int | None:
        return self._request_ns

    @property
    def next_ns(self) -> int | None:
        due_ns = self._request_ns
        notification_ns = self._notification_ns()
        if notification_ns is not None:
            return notification_ns if due_ns is None else min(due_ns, notification_ns)
        return due_ns

    @property
    def has_guest_input(self) -> bool:
        """Whether devices have queued input for a waiting guest."""
        devices = self._devices
        return self._waiting and devices is not None and devices.has_input

    def devices_changed(self) -> None:
        """Report device input, such as console input queued by the caller."""
        if self._waiting and self._on_ready is not None:
            self._on_ready()

    def _notification_ns(self) -> int | None:
        if self._devices is None or not self._devices.has_notifications:
            return None
        now_ns = self._now_ns()
        # FREE_UNTIL may have let the guest run up to its limit without
        # reporting its precise time. Inject interrupts no earlier than that
        # limit, so an IRQ's GET can never move the guest backwards.
        if self._free_until_ns is None:
            return now_ns
        return max(now_ns, self._free_until_ns)

    def _watch_devices(self) -> None:
        if self._waiting and self._devices is not None:
            self._watch(set(self._devices.read_fds), set(self._devices.write_fds))

    def _on_device_ready(self) -> None:
        # Service the readiness once, even when the caller defers its turn.
        self._watch(set(), set())
        self.devices_changed()

    def _watch(self, readers: set[int], writers: set[int]) -> None:
        loop = self._loop
        if loop is None:
            return
        for fd in self._readers - readers:
            loop.remove_reader(fd)
        for fd in self._writers - writers:
            loop.remove_writer(fd)
        for fd in sorted(readers - self._readers):
            loop.add_reader(fd, self._on_device_ready)
        for fd in sorted(writers - self._writers):
            loop.add_writer(fd, self._on_device_ready)
        self._readers, self._writers = readers, writers

    def service_guest_output(self) -> None:
        """Receive ready device traffic from a waiting guest without blocking."""
        if not self._waiting:
            return
        self._watch(set(), set())
        devices = self._devices
        if devices is None:
            return
        try:
            readable, writable, _ = select.select(
                devices.read_fds, devices.write_fds, [], 0
            )
            devices.service(readable, writable)
        except Exception as exc:
            self._fail_sync(exc)

    def deliver_guest_input(self, deadline: float) -> None:
        """Publish input to a waiting guest and settle any interrupts due now."""
        if not self._waiting:
            return
        devices = self._devices
        if devices is None:
            return
        try:
            devices.deliver_input()
            now_ns = self._now_ns()
            if self._notification_ns() == now_ns:
                self._guest_ns = max(self._guest_ns, now_ns)
                self._settle_notifications(deadline)
            self._watch_devices()
        except Exception as exc:
            self._fail_sync(exc)

    def _settle_notifications(self, deadline: float) -> None:
        """Let the waiting guest register the interrupt before time advances."""
        assert self._devices is not None
        self._devices.flush_notifications()
        while self._devices.notifications_pending:
            if self._poll(deadline, notifications_only=True):
                message = self._read_frame()
                if message is not None and message[0] != _Op.ACK:
                    self._answer(*message)
            self._devices.flush_notifications()

    def _serve(self, deadline: float, *, hold: bool) -> int | None:
        """Answer the running guest until it hands back its turn.

        Returns None once the guest waits. With ``hold``, an UPDATE ends it
        too: the guest stays blocked for its ACK, and this returns the time it
        reports. Devices are watched in the event loop only while it waits.
        """
        while True:
            op, seq, value = self._receive(deadline)
            if op == _Op.ACK:
                # The guest acknowledges FREE_UNTIL and RUN.
                continue
            if op == _Op.WAIT:
                self._send(_Op.ACK, seq, 0)
                self._waiting = True
                self._watch_devices()
                return None
            if hold and op == _Op.UPDATE:
                self._guest_ns, self._update_seq = value, seq
                self._watch(set(), set())
                return value
            self._answer(op, seq, value)

    def _answer(self, op: int, seq: int, value: int) -> None:
        if op == _Op.START:
            # UML closes both fds after processing the START ACK. Sending
            # /dev/null twice provides two descriptors and selects socket mode.
            fd = os.open(os.devnull, os.O_RDWR)
            try:
                self._send(_Op.ACK, seq, 0, [fd, fd])
            finally:
                os.close(fd)
            return

        reply = 0
        if op == _Op.REQUEST:
            # Each request replaces the previous one.
            self._request_ns = value
        elif op == _Op.GET:
            reply = self._guest_ns
        elif op == _Op.GET_TOD:
            reply = self._wall_clock_start_ns + self._guest_ns
            if reply > _MAX_WALL_CLOCK_NS:
                raise ValueError(
                    "UML wall-clock time is outside the supported date range"
                )
        elif op == _Op.UPDATE:
            self._guest_ns = value
        elif op != _Op.BROADCAST:
            raise RuntimeError(f"unexpected UML time-travel message: op={op}")
        self._send(_Op.ACK, seq, reply)

    def _run(self, free_until_ns: int) -> None:
        """Resume the guest at exactly the time it requested."""
        assert self._conn is not None and self._request_ns is not None
        self._guest_ns, self._request_ns = self._request_ns, None
        free_until = self._free_until_ns = max(free_until_ns, self._guest_ns)
        free_seq = self._next_seq()
        self._conn.sendall(
            _MESSAGE.pack(_Op.FREE_UNTIL, free_seq, free_until)
            + _MESSAGE.pack(_Op.RUN, self._next_seq(), self._guest_ns)
        )

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) % (1 << 32)
        return self._seq

    @staticmethod
    def _validate_u64_ns(value: int, name: str) -> None:
        if type(value) is not int:
            raise TypeError(f"{name} must be an integer, got {type(value).__name__}")
        if not 0 <= value < (1 << 64):
            raise ValueError(f"{name} must fit in unsigned 64-bit nanoseconds")

    def resume(self, free_until_ns: int, deadline: float) -> int | None:
        """Run the guest from its request, free until a limit.

        Returns None once the guest waits. At an UPDATE, it returns the time
        the guest reports, and the guest stays there until `proceed()`.
        """
        if self._conn is None:
            raise RuntimeError("time-travel calendar is not connected")
        if self._update_seq is not None:
            raise RuntimeError("UML guest is held at an UPDATE; call proceed()")
        if self._request_ns is None:
            raise RuntimeError("UML guest has no pending run request")
        self._validate_u64_ns(free_until_ns, "free_until_ns")
        try:
            self._waiting = False
            self._watch(set(), set())
            self._run(free_until_ns)
            return self._serve(deadline, hold=True)
        except Exception as exc:
            self._fail_sync(exc)
            return None

    def proceed(self, free_until_ns: int, deadline: float) -> int | None:
        """Let the guest go on from its UPDATE, free until a new limit.

        Returns like `resume()`.
        """
        if self._conn is None:
            raise RuntimeError("time-travel calendar is not connected")
        if self._update_seq is None:
            raise RuntimeError("UML guest is not held at an UPDATE")
        self._validate_u64_ns(free_until_ns, "free_until_ns")
        if free_until_ns < self._guest_ns:
            raise ValueError("free_until_ns must not precede guest time")
        update_seq, self._update_seq = self._update_seq, None
        try:
            messages = _MESSAGE.pack(_Op.ACK, update_seq, 0)
            if free_until_ns != self._free_until_ns:
                # The guest applies the new limit before the ACK releases it.
                self._free_until_ns = free_until_ns
                messages = (
                    _MESSAGE.pack(_Op.FREE_UNTIL, self._next_seq(), free_until_ns)
                    + messages
                )
            self._conn.sendall(messages)
            return self._serve(deadline, hold=True)
        except Exception as exc:
            self._fail_sync(exc)
            return None

    def _on_readable(self) -> None:
        """Waiting guests exchange time messages during notification delivery."""
        if self._conn is None:
            return
        try:
            data = os.read(self._conn.fileno(), 1)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if data:
            self._fail(RuntimeError("UML guest sent a message while waiting"))
        else:
            self.close()
            if self._on_failure is not None:
                self._on_failure(EOFError("UML guest exited while waiting"))

    def _fail(self, exc: Exception) -> None:
        _log.warning("UML time-travel calendar %s: %s", self.path.name, exc)
        self.close()
        if self._on_failure is not None:
            self._on_failure(exc)

    def _fail_sync(self, exc: Exception) -> None:
        self._fail(exc)
        if self._on_failure is None:
            raise exc

    def _poll(self, deadline: float, *, notifications_only: bool = False) -> bool:
        """Service the guest's backend while waiting for a time-travel frame."""
        assert self._conn is not None
        fd = self._conn.fileno()
        watched = [fd]
        devices = self._devices
        write_fds: Collection[int] = ()
        if devices is not None:
            write_fds = devices.write_fds
            if notifications_only:
                notification_fds = devices.notification_fds
                watched.extend(notification_fds)
                write_fds = tuple(fd for fd in write_fds if fd in notification_fds)
            else:
                watched.extend(devices.transport_read_fds)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("UML guest did not yield before deadline")
        readable, writable, _ = select.select(watched, write_fds, [], remaining)
        if devices is not None:
            device_readable = [ready_fd for ready_fd in readable if ready_fd != fd]
            devices.service(device_readable, writable)
        return fd in readable

    def _read_frame(self) -> tuple[int, int, int] | None:
        assert self._conn is not None
        try:
            chunk = os.read(self._conn.fileno(), _MESSAGE.size - len(self._frame))
        except BlockingIOError:
            return None
        if not chunk:
            raise EOFError("UML guest closed its time-travel socket")
        self._frame.extend(chunk)
        if len(self._frame) != _MESSAGE.size:
            return None
        message = _MESSAGE.unpack(self._frame)
        self._frame.clear()
        return message

    def _receive(self, deadline: float) -> tuple[int, int, int]:
        while True:
            if self._poll(deadline) and (message := self._read_frame()) is not None:
                return message

    def _send(
        self, op: int, seq: int, value: int, fds: list[int] | None = None
    ) -> None:
        assert self._conn is not None
        data = _MESSAGE.pack(op, seq, value)
        if fds:
            socket.send_fds(self._conn, [data], fds)
        else:
            self._conn.sendall(data)


__all__ = ["UML_TIMEOUT", "GuestDevices", "TimeTravelCalendar"]
