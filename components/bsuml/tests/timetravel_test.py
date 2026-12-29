# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Protocol contracts of the UML time-travel calendar, without a kernel.

A socket client plays the guest. Each test decides when the guest runs and
calls the calendar the way a scheduler would.
"""

from __future__ import annotations

import os
import select
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from bsuml import timetravel
from bsuml.timetravel import TimeTravelCalendar, _Op

_MESSAGE = timetravel._MESSAGE
_WAIT_FOREVER = 2**64 - 1


class _Loop:
    """The part of an event loop the calendar uses, with a settable time."""

    def __init__(self) -> None:
        self.now_ns = 0
        self.readers: dict[object, Callable[[], None]] = {}

    def add_reader(self, fd: object, callback: Callable[[], None]) -> None:
        self.readers[fd] = callback

    def remove_reader(self, fd: object) -> bool:
        return self.readers.pop(fd, None) is not None

    def is_closed(self) -> bool:
        return False


class _Guest:
    """The guest's end of the time-travel socket."""

    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(str(path))
        self.sock.settimeout(5)
        self._seq = 0

    def send(self, op: int, value: int = 0) -> int:
        self._seq += 1
        self.sock.sendall(_MESSAGE.pack(op, self._seq, value))
        return self._seq

    def receive(self) -> tuple[int, int, int]:
        data = b""
        while len(data) < _MESSAGE.size:
            chunk = self.sock.recv(_MESSAGE.size - len(data))
            assert chunk, "the calendar closed the socket"
            data += chunk
        return _MESSAGE.unpack(data)

    def acks(self, count: int) -> list[int]:
        """Read count replies, which must all be ACKs, and return their seqs."""
        replies = [self.receive() for _ in range(count)]
        assert [op for op, _, _ in replies] == [_Op.ACK] * count
        return [seq for _, seq, _ in replies]

    def disconnected(self) -> bool:
        # Closing with unread guest data resets the connection instead.
        try:
            return self.sock.recv(1) == b""
        except ConnectionResetError:
            return True

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def failures():
    return []


@pytest.fixture
def calendar(tmp_path, failures):
    calendar = TimeTravelCalendar(tmp_path / "guest.tt", on_failure=failures.append)
    calendar.listen()
    yield calendar
    calendar.close()


@pytest.fixture
def loop():
    return _Loop()


@pytest.fixture
def guest(calendar):
    guest = _Guest(calendar.path)
    yield guest
    guest.close()


def _connect(calendar, loop, devices=None, on_ready=None) -> None:
    calendar.connect(
        loop,
        now_ns=lambda: loop.now_ns,
        alive=lambda: True,
        devices=devices,
        on_ready=on_ready,
    )


def _deadline() -> float:
    return time.monotonic() + timetravel.UML_TIMEOUT


def test_boot_answers_the_handshake_at_the_launch_instant(
    calendar, loop, guest
) -> None:
    loop.now_ns = 1_000_000
    start = guest.send(_Op.START)
    tod = guest.send(_Op.GET_TOD)
    get = guest.send(_Op.GET)
    # A booting guest's UPDATE is answered at once.
    update = guest.send(_Op.UPDATE, 1_000_000)
    request = guest.send(_Op.REQUEST, 1_500_000)
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)

    _connect(calendar, loop)

    data, fds, _, _ = socket.recv_fds(guest.sock, _MESSAGE.size, 2)
    for fd in fds:
        os.close(fd)
    # UML closes two shared-memory descriptors from this ACK, received or not.
    assert (_MESSAGE.unpack(data), len(fds)) == ((_Op.ACK, start, 0), 2)
    assert guest.receive() == (_Op.ACK, tod, 1_000_000)
    assert guest.receive() == (_Op.ACK, get, 1_000_000)
    assert guest.acks(3) == [update, request, wait]
    assert (calendar.request_ns, calendar.next_ns) == (1_500_000, 1_500_000)
    assert not calendar.path.exists()


def test_get_tod_adds_elapsed_time_to_the_configured_start(tmp_path, loop) -> None:
    calendar = TimeTravelCalendar(
        tmp_path / "guest.tt",
        wall_clock_start=datetime.fromisoformat("2026-12-12T09:30:00.000001+08:00"),
    )
    with closing(calendar):
        calendar.listen()
        with closing(_Guest(calendar.path)) as guest:
            loop.now_ns = 1_000_000
            tod = guest.send(_Op.GET_TOD)
            get = guest.send(_Op.GET)
            wait = guest.send(_Op.WAIT, _WAIT_FOREVER)

            _connect(calendar, loop)

            assert guest.receive() == (_Op.ACK, tod, 1_797_039_000_001_001_000)
            assert guest.receive() == (_Op.ACK, get, loop.now_ns)
            assert guest.acks(1) == [wait]


@pytest.mark.parametrize(
    "start", ["2026-12-12T09:30:00", "1969-12-31T23:59:59Z", "2263-01-01T00:00:00Z"]
)
def test_calendar_rejects_unrepresentable_wall_clock_start(tmp_path, start) -> None:
    with pytest.raises(ValueError, match="UML wall_clock_start"):
        TimeTravelCalendar(
            tmp_path / "guest.tt", wall_clock_start=datetime.fromisoformat(start)
        )


def test_resume_runs_the_guest_at_its_request_until_the_free_limit(
    calendar, loop, guest
) -> None:
    loop.now_ns = 1_000_000
    guest.send(_Op.REQUEST, 2_000_999)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    guest.acks(2)

    # The guest acknowledges the grant, reads its time and asks for more.
    guest.send(_Op.ACK)
    guest.send(_Op.ACK)
    get = guest.send(_Op.GET)
    request = guest.send(_Op.REQUEST, 2_001_000)
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_ns = 2_000_000
    calendar.resume(2_001_000, _deadline())

    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_001_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_999)
    assert guest.receive() == (_Op.ACK, get, 2_000_999)
    assert guest.acks(2) == [request, wait]
    assert calendar.request_ns == 2_001_000

    # A limit before the requested time cannot hold the guest back.
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    calendar.resume(2_000_500, _deadline())

    assert guest.receive() == (_Op.FREE_UNTIL, 3, 2_001_000)
    assert guest.receive() == (_Op.RUN, 4, 2_001_000)
    assert guest.acks(1) == [wait]
    assert calendar.request_ns is None


def test_update_holds_the_guest_until_it_proceeds_with_a_new_limit(
    calendar, loop, guest
) -> None:
    device, peer = socket.socketpair()
    services = []
    ready = []
    devices = SimpleNamespace(
        read_fds=(device.fileno(),),
        transport_read_fds=(),
        write_fds=(),
        notification_fds=(),
        has_input=False,
        has_notifications=False,
        notifications_pending=False,
        service=lambda readable, writable: services.append("output"),
        deliver_input=lambda: services.append("input"),
        flush_notifications=lambda: None,
    )
    try:
        guest.send(_Op.REQUEST, 2_000_999)
        guest.send(_Op.WAIT, _WAIT_FOREVER)
        _connect(calendar, loop, devices, on_ready=lambda: ready.append(True))
        guest.acks(2)
        assert device.fileno() in loop.readers

        guest.send(_Op.ACK)
        guest.send(_Op.ACK)
        update = guest.send(_Op.UPDATE, 2_300_400)
        loop.now_ns = 2_000_000
        assert calendar.resume(2_500_000, _deadline()) == 2_300_400

        assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_500_000)
        assert guest.receive() == (_Op.RUN, 2, 2_000_999)
        # The guest stays blocked for its ACK, and its devices wait with it.
        assert not select.select([guest.sock], [], [], 0)[0]
        assert device.fileno() not in loop.readers
        services.clear()
        devices.has_input = True
        calendar.devices_changed()
        assert not calendar.has_guest_input
        assert not ready
        calendar.service_guest_output()
        calendar.deliver_guest_input(_deadline())
        assert services == []
        assert device.fileno() not in loop.readers

        guest.send(_Op.ACK)
        same_us = guest.send(_Op.UPDATE, 2_300_700)
        loop.now_ns = 2_300_000
        assert calendar.proceed(2_301_000, _deadline()) == 2_300_700
        assert guest.receive() == (_Op.FREE_UNTIL, 3, 2_301_000)
        assert guest.acks(1) == [update]

        # An unchanged limit needs no FREE_UNTIL.
        wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
        assert calendar.proceed(2_301_000, _deadline()) is None
        assert guest.acks(2) == [same_us, wait]
        assert device.fileno() in loop.readers
        assert calendar.next_ns is None
        assert calendar.has_guest_input
        calendar.devices_changed()
        assert ready == [True]
    finally:
        device.close()
        peer.close()


def test_device_readiness_is_rearmed_after_delivering_input(
    calendar, loop, guest, failures
) -> None:
    device, peer = socket.socketpair()
    with device, peer:
        fd = device.fileno()
        received = []
        deliveries = []
        watched_on_ready = []

        def service(readable, writable):
            if fd in readable:
                received.append(device.recv(1024))

        def on_ready():
            watched_on_ready.append(fd in loop.readers)

        devices = SimpleNamespace(
            read_fds=(fd,),
            transport_read_fds=(),
            write_fds=(),
            notification_fds=(),
            has_input=False,
            has_notifications=False,
            notifications_pending=False,
            service=service,
            deliver_input=lambda: deliveries.append(True),
            flush_notifications=lambda: None,
        )
        guest.send(_Op.WAIT, _WAIT_FOREVER)
        _connect(calendar, loop, devices, on_ready=on_ready)
        guest.acks(1)

        for index, payload in enumerate((b"first", b"second"), 1):
            peer.sendall(payload)
            assert select.select([fd], [], [], 0)[0] == [fd]
            loop.readers[fd]()
            assert not calendar.has_guest_input
            assert fd not in loop.readers
            assert watched_on_ready == [False] * index
            assert len(received) == index - 1
            assert select.select([fd], [], [], 0)[0] == [fd]

            calendar.service_guest_output()
            assert len(received) == index
            assert received[-1] == payload
            assert not select.select([fd], [], [], 0)[0]
            assert fd not in loop.readers
            assert len(deliveries) == index - 1

            calendar.deliver_guest_input(_deadline())
            assert len(deliveries) == index
            assert fd in loop.readers

    assert failures == []


def test_input_reported_while_reading_output_is_delivered_in_the_input_phase(
    calendar, loop, guest
):
    ready = []

    def service(readable, writable):
        devices.has_input = True
        calendar.devices_changed()

    devices = SimpleNamespace(
        read_fds=(),
        transport_read_fds=(),
        write_fds=(),
        notification_fds=(),
        has_input=False,
        has_notifications=False,
        service=lambda readable, writable: None,
        deliver_input=lambda: setattr(devices, "has_input", False),
    )
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop, devices, on_ready=lambda: ready.append(True))
    guest.acks(1)

    assert not calendar.has_guest_input
    devices.service = service
    calendar.service_guest_output()
    assert calendar.has_guest_input
    assert ready == [True]
    calendar.deliver_guest_input(_deadline())
    assert not calendar.has_guest_input


def test_virtio_notification_after_a_run_waits_for_the_free_limit(
    calendar, loop, guest
) -> None:
    devices = SimpleNamespace(
        read_fds=(),
        transport_read_fds=(),
        write_fds=(),
        notification_fds=(),
        has_input=False,
        has_notifications=False,
        notifications_pending=False,
        service=lambda readable, writable: None,
        deliver_input=lambda: None,
        flush_notifications=lambda: setattr(devices, "has_notifications", False),
    )
    guest.send(_Op.REQUEST, 2_000_768)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop, devices)
    guest.acks(2)

    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_ns = 2_000_768
    calendar.resume(2_001_000, _deadline())
    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_001_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_768)
    assert guest.acks(1) == [wait]

    devices.has_notifications = True
    calendar.devices_changed()
    # The guest may have run unseen up to its FREE_UNTIL limit, so an
    # interrupt is due no earlier than that.
    assert calendar.next_ns == 2_001_000
    calendar.deliver_guest_input(_deadline())
    assert devices.has_notifications

    loop.now_ns = 2_001_000
    calendar.deliver_guest_input(_deadline())
    assert not devices.has_notifications
    assert calendar.next_ns is None


def test_notification_ack_services_the_clock_without_receiving_guest_output(
    calendar, loop, guest, failures
):
    device, output_peer = socket.socketpair()
    notification, notification_peer = socket.socketpair()
    with device, output_peer, notification, notification_peer:
        device_fd = device.fileno()
        notification_fd = notification.fileno()
        notification_peer.settimeout(2)
        output = []

        def service(readable, writable):
            if device_fd in readable:
                output.append(device.recv(1))
            if notification_fd in readable:
                assert notification.recv(1) == b"a"
                devices.notifications_pending = False

        def notify():
            if devices.has_notifications:
                devices.has_notifications = False
                devices.notifications_pending = True
                notification.sendall(b"i")

        devices = SimpleNamespace(
            read_fds=(device_fd, notification_fd),
            transport_read_fds=(device_fd, notification_fd),
            write_fds=(),
            notification_fds=(notification_fd,),
            has_input=False,
            has_notifications=False,
            notifications_pending=False,
            service=service,
            deliver_input=lambda: setattr(devices, "has_notifications", True),
            flush_notifications=notify,
        )
        guest.send(_Op.WAIT, _WAIT_FOREVER)
        _connect(calendar, loop, devices)
        guest.acks(1)

        def acknowledge_interrupt():
            assert notification_peer.recv(1) == b"i"
            output_peer.sendall(b"t")
            get = guest.send(_Op.GET)
            assert guest.receive() == (_Op.ACK, get, loop.now_ns)
            request = guest.send(_Op.REQUEST, loop.now_ns)
            assert guest.acks(1) == [request]
            notification_peer.sendall(b"a")

        calendar.service_guest_output()
        with ThreadPoolExecutor(max_workers=1) as executor:
            acknowledgement = executor.submit(acknowledge_interrupt)
            calendar.deliver_guest_input(time.monotonic() + 2)
            acknowledgement.result()

        assert failures == []
        assert calendar.request_ns == loop.now_ns
        assert output == []
        assert device_fd in loop.readers
        calendar.service_guest_output()
        assert output == [b"t"]


@pytest.mark.parametrize(
    ("requests", "resumed_ns"),
    [((3_000_000, 5_000_000), 5_000_000), ((5_000_000, 3_000_000), 3_000_000)],
    ids=["later", "earlier"],
)
def test_each_request_replaces_the_previous_one(
    calendar, loop, guest, requests, resumed_ns
) -> None:
    loop.now_ns = 1_000_000
    for request in requests:
        guest.send(_Op.REQUEST, request)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    guest.acks(3)

    assert calendar.request_ns == resumed_ns
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_ns = resumed_ns
    calendar.resume(resumed_ns + 1_000, _deadline())
    assert guest.receive() == (_Op.FREE_UNTIL, 1, resumed_ns + 1_000)
    assert guest.receive() == (_Op.RUN, 2, resumed_ns)


def test_wait_without_a_request_is_never_due(calendar, loop, guest) -> None:
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    guest.acks(1)
    assert (calendar.request_ns, calendar.next_ns) == (None, None)
    assert list(loop.readers) == [calendar._conn]


def test_reads_a_frame_across_short_socket_reads(
    calendar, loop, guest, monkeypatch
) -> None:
    def short_read(fd: int, size: int) -> bytes:
        return os.read(fd, min(size, 5))

    monkeypatch.setattr(timetravel, "os", SimpleNamespace(read=short_read))
    request = guest.send(_Op.REQUEST, 5_000_000)
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_ns = 1_000_000
    _connect(calendar, loop)

    assert guest.acks(2) == [request, wait]
    assert calendar.request_ns == 5_000_000


def test_close_disconnects_the_guest(calendar, loop, guest) -> None:
    guest.send(_Op.REQUEST, 5_000_000)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_ns = 1_000_000
    _connect(calendar, loop)
    guest.acks(2)

    calendar.close()

    assert calendar.next_ns is None
    assert loop.readers == {}
    assert guest.disconnected()


def test_guest_exit_while_waiting_closes_quietly(
    calendar, loop, guest, failures, capsys
) -> None:
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    guest.acks(1)

    guest.close()
    (on_readable,) = loop.readers.values()
    on_readable()

    assert loop.readers == {}
    (failure,) = failures
    assert isinstance(failure, EOFError)
    assert "exited while waiting" in str(failure)
    assert "time-travel calendar" not in capsys.readouterr().err


def test_message_from_a_waiting_guest_disconnects_it(
    calendar, loop, guest, failures
) -> None:
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    guest.acks(1)

    guest.send(_Op.GET)
    (on_readable,) = loop.readers.values()
    on_readable()

    assert loop.readers == {}
    assert guest.disconnected()
    (failure,) = failures
    assert isinstance(failure, RuntimeError)
    assert "sent a message while waiting" in str(failure)


def test_guest_exit_during_a_turn_reports_failure(
    calendar, loop, guest, failures
) -> None:
    request = guest.send(_Op.REQUEST, 2_000_000)
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    assert guest.acks(2) == [request, wait]

    guest.sock.shutdown(socket.SHUT_WR)
    loop.now_ns = 2_000_000
    calendar.resume(2_001_000, _deadline())

    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_001_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_000)
    assert guest.disconnected()
    assert loop.readers == {}
    (failure,) = failures
    assert isinstance(failure, EOFError)
    assert "closed its time-travel socket" in str(failure)


def test_unexpected_operation_fails_the_boot(calendar, loop, guest) -> None:
    guest.send(_Op.FREE_UNTIL, 1_000)
    with pytest.raises(RuntimeError, match="unexpected UML time-travel message"):
        _connect(calendar, loop)


def test_guest_that_exits_before_connecting_fails_at_once(calendar, loop) -> None:
    with pytest.raises(RuntimeError, match="exited before it connected"):
        calendar.connect(loop, now_ns=lambda: loop.now_ns, alive=lambda: False)


def test_silent_guest_times_out(calendar, loop, guest, monkeypatch) -> None:
    monkeypatch.setattr(timetravel, "UML_TIMEOUT", 0.2)
    with pytest.raises(TimeoutError, match="did not yield"):
        _connect(calendar, loop)


def test_guest_must_yield_even_when_it_keeps_requesting_time(
    calendar, loop, guest, monkeypatch
) -> None:
    wall_clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(
        timetravel, "time", SimpleNamespace(monotonic=lambda: wall_clock.now)
    )
    monkeypatch.setattr(timetravel, "UML_TIMEOUT", 2)
    answer = calendar._answer

    def answer_after_delay(op: int, seq: int, value: int) -> None:
        answer(op, seq, value)
        wall_clock.now += 1

    monkeypatch.setattr(calendar, "_answer", answer_after_delay)
    requests = [guest.send(_Op.GET) for _ in range(3)]
    guest.send(_Op.WAIT, _WAIT_FOREVER)

    with pytest.raises(TimeoutError, match="did not yield before deadline"):
        _connect(calendar, loop)

    assert guest.acks(2) == requests[:2]


def test_devices_are_serviced_while_the_guest_runs(
    calendar, loop, guest, monkeypatch
) -> None:
    # Without servicing, the guest blocks on its full device pipe until timeout.
    monkeypatch.setattr(timetravel, "UML_TIMEOUT", 5)
    line = b"x" * 1023 + b"\n"
    lines = 256
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    received = bytearray()

    def service(readable, writable):
        if read_fd in readable:
            while True:
                try:
                    chunk = os.read(read_fd, 65536)
                except BlockingIOError:
                    return
                if not chunk:
                    return
                received.extend(chunk)

    devices = SimpleNamespace(
        read_fds=(),
        transport_read_fds=(read_fd,),
        write_fds=(),
        notification_fds=(),
        has_input=False,
        has_notifications=False,
        notifications_pending=False,
        service=service,
        deliver_input=lambda: None,
        flush_notifications=lambda: None,
    )

    # Like UML in external time-travel mode: blocking writes, then WAIT.
    def run_guest() -> None:
        try:
            data = memoryview(line * lines)
            while data:
                data = data[os.write(write_fd, data) :]
            guest.send(_Op.WAIT, _WAIT_FOREVER)
        finally:
            os.close(write_fd)

    thread = threading.Thread(target=run_guest, daemon=True)
    thread.start()
    try:
        _connect(calendar, loop, devices)
        thread.join(timeout=5)
        service((read_fd,), ())
    finally:
        os.close(read_fd)

    assert not thread.is_alive()
    assert received == line * lines


def test_resume_and_proceed_enforce_preconditions_and_error_reporting(
    tmp_path, loop
) -> None:
    calendar = TimeTravelCalendar(tmp_path / "tt.sock")
    with pytest.raises(RuntimeError, match="not connected"):
        calendar.resume(1_000, time.monotonic() + 5)
    with pytest.raises(RuntimeError, match="not connected"):
        calendar.proceed(1_000, time.monotonic() + 5)

    calendar.listen()
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    peer.connect(str(calendar.path))
    peer.sendall(_MESSAGE.pack(_Op.WAIT, 1, _WAIT_FOREVER))
    try:
        _connect(calendar, loop)
        with pytest.raises(RuntimeError, match="no pending run request"):
            calendar.resume(1_000, time.monotonic() + 5)
        with pytest.raises(RuntimeError, match="not held at an UPDATE"):
            calendar.proceed(1_000, time.monotonic() + 5)
    finally:
        peer.close()
        calendar.close()
        calendar.close()


def test_proceed_validates_free_until_and_raises_without_on_failure(
    tmp_path, loop
) -> None:
    calendar = TimeTravelCalendar(tmp_path / "tt.sock")
    calendar.listen()
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    peer.connect(str(calendar.path))
    peer.sendall(
        _MESSAGE.pack(_Op.REQUEST, 1, 2_000) + _MESSAGE.pack(_Op.WAIT, 2, _WAIT_FOREVER)
    )
    try:
        _connect(calendar, loop)
        peer.sendall(_MESSAGE.pack(_Op.UPDATE, 3, 2_500))
        assert calendar.resume(3_000, time.monotonic() + 5) == 2_500

        with pytest.raises(ValueError, match="precede guest time"):
            calendar.proceed(2_499, time.monotonic() + 5)

        # Equal boundary is allowed; simulate EOF before WAIT so sync call raises.
        peer.shutdown(socket.SHUT_WR)
        with pytest.raises(EOFError, match="closed its time-travel socket"):
            calendar.proceed(2_500, time.monotonic() + 5)
    finally:
        peer.close()
        calendar.close()


def test_sync_failure_reports_once_when_on_failure_is_configured(
    tmp_path, loop
) -> None:
    failures: list[Exception] = []
    calendar = TimeTravelCalendar(tmp_path / "tt.sock", on_failure=failures.append)
    calendar.listen()
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    peer.connect(str(calendar.path))
    peer.sendall(
        _MESSAGE.pack(_Op.REQUEST, 1, 2_000) + _MESSAGE.pack(_Op.WAIT, 2, _WAIT_FOREVER)
    )
    try:
        _connect(calendar, loop)
        peer.shutdown(socket.SHUT_WR)
        assert calendar.resume(3_000, time.monotonic() + 5) is None
        assert len(failures) == 1
        assert isinstance(failures[0], EOFError)
    finally:
        peer.close()
        calendar.close()


def test_connect_handshake_failure_releases_resources_on_close(tmp_path, loop) -> None:
    calendar = TimeTravelCalendar(tmp_path / "tt.sock")
    calendar.listen()
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    peer.connect(str(calendar.path))
    peer.shutdown(socket.SHUT_WR)
    try:
        with pytest.raises(EOFError, match="closed its time-travel socket"):
            _connect(calendar, loop)
    finally:
        peer.close()
        calendar.close()
    assert calendar._conn is None
    assert calendar._loop is None


def test_invalid_free_until_preserves_request_and_update_for_retry(
    calendar, loop, guest, failures
) -> None:
    guest.send(_Op.REQUEST, 2_000)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    guest.acks(2)

    for bad, exc_type in (
        (1 << 64, ValueError),
        (-1, ValueError),
        (True, TypeError),
        (3000.5, TypeError),
    ):
        with pytest.raises(exc_type):
            calendar.resume(bad, _deadline())  # type: ignore[arg-type]
    assert failures == []
    assert not select.select([guest.sock], [], [], 0)[0]
    assert calendar.request_ns == 2_000

    # Valid retry on the preserved REQUEST succeeds and pauses at UPDATE 2_500.
    guest.send(_Op.ACK)
    guest.send(_Op.ACK)
    update = guest.send(_Op.UPDATE, 2_500)
    assert calendar.resume(3_000, _deadline()) == 2_500
    assert guest.receive() == (_Op.FREE_UNTIL, 1, 3_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000)

    for bad, exc_type in (
        (1 << 64, ValueError),
        (2_499, ValueError),
        (True, TypeError),
        (3000.5, TypeError),
    ):
        with pytest.raises(exc_type):
            calendar.proceed(bad, _deadline())  # type: ignore[arg-type]
    assert failures == []
    assert not select.select([guest.sock], [], [], 0)[0]

    # Valid retry on the preserved UPDATE succeeds.
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    assert calendar.proceed(3_000, _deadline()) is None
    assert guest.acks(2) == [update, wait]
    assert failures == []


def test_calendar_is_single_use_and_clears_partial_frame_on_close(
    tmp_path, loop
) -> None:
    calendar = TimeTravelCalendar(tmp_path / "tt.sock")
    calendar.listen()
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    peer.connect(str(calendar.path))
    # Send only the first 4 bytes of a REQUEST frame, then close to leave a
    # partial frame in the buffer.
    peer.sendall(_MESSAGE.pack(_Op.REQUEST, 1, 2_000)[:4])
    peer.shutdown(socket.SHUT_WR)
    try:
        with pytest.raises(EOFError, match="closed its time-travel socket"):
            _connect(calendar, loop)
    finally:
        peer.close()
        calendar.close()

    assert calendar._frame == bytearray()
    with pytest.raises(RuntimeError, match="single-use"):
        calendar.listen()
    with pytest.raises(RuntimeError, match="single-use"):
        _connect(calendar, loop)
