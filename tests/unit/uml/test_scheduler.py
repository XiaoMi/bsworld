# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BSWorld's UML scheduling on the BabbleSim clock, without a kernel.

A socket client plays the guest. Most tests use a fake loop to inspect the
calendar's timers and select when to fire them.
"""

from __future__ import annotations

import asyncio
import select
import socket
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from bscontroller.runtime.event_loop import ControllerEventLoop
from bsuml import timetravel
from bsuml.timetravel import TimeTravelCalendar, _Op
from tests.unit.helpers import FakeClock

from bsworld.uml import scheduler as scheduler_module
from bsworld.uml.scheduler import TimeTravelScheduler

_MESSAGE = timetravel._MESSAGE
_WAIT_FOREVER = 2**64 - 1


class _Timer:
    def __init__(self, when_us: int, callback: Callable[[], None]) -> None:
        self.when_us = when_us
        self.callback = callback
        self.cancelled = False
        self.fired = False

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        """Run the callback as the loop would at self.when_us, even if cancelled."""
        self.fired = True
        self.callback()


class _Loop:
    """The part of a Controller's loop the scheduler uses, driven by the test.

    ``work_us`` is when the Controller next acts, as far as the loop knows.
    """

    def __init__(self, now_us: int = 0) -> None:
        self.now_us = now_us
        self.work_us = 0
        self.timers: list[_Timer] = []
        self.readers: dict[object, Callable[[], None]] = {}

    def call_at_us(self, when_us: int, callback: Callable[..., None], *args) -> _Timer:
        timer = _Timer(when_us, partial(callback, *args))
        self.timers.append(timer)
        return timer

    def next_work_us(self) -> int:
        return max(self.now_us, self.work_us)

    def add_reader(self, fd: object, callback: Callable[[], None]) -> None:
        self.readers[fd] = callback

    def remove_reader(self, fd: object) -> bool:
        return self.readers.pop(fd, None) is not None

    def is_closed(self) -> bool:
        return False

    def pending(self) -> list[_Timer]:
        return [t for t in self.timers if not (t.cancelled or t.fired)]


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


def _connect(calendar, loop, devices=None) -> TimeTravelScheduler:
    scheduler = TimeTravelScheduler(loop, calendar)
    calendar.connect(
        loop,
        now_ns=scheduler.now_ns,
        alive=lambda: True,
        devices=devices,
        on_ready=scheduler.io_ready,
    )
    scheduler.start()
    return scheduler


def test_request_is_due_at_its_microsecond_and_resumed_at_its_nanosecond(
    calendar, loop, guest
) -> None:
    loop.now_us = 1_000
    guest.send(_Op.REQUEST, 2_000_999)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop)
    guest.acks(2)
    (timer,) = loop.pending()
    assert timer.when_us == 2_000

    # The guest acknowledges the grant and requests the next microsecond.
    guest.send(_Op.ACK)
    guest.send(_Op.ACK)
    get = guest.send(_Op.GET)
    request = guest.send(_Op.REQUEST, 2_001_000)
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_us = 2_000
    timer.fire()

    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_001_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_999)
    assert guest.receive() == (_Op.ACK, get, 2_000_999)
    assert guest.acks(2) == [request, wait]
    (next_timer,) = loop.pending()
    assert next_timer.when_us == 2_001

    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_us = 2_001
    next_timer.fire()

    assert guest.receive() == (_Op.FREE_UNTIL, 3, 2_002_000)
    assert guest.receive() == (_Op.RUN, 4, 2_001_000)
    assert guest.acks(1) == [wait]
    assert loop.pending() == []


def test_request_within_the_current_microsecond_runs_without_a_timer(
    calendar, loop, guest
) -> None:
    loop.now_us = 2_000
    guest.send(_Op.REQUEST, 2_000_400)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    guest.send(_Op.ACK)
    guest.send(_Op.ACK)
    guest.send(_Op.REQUEST, 5_000_000)
    guest.send(_Op.WAIT, _WAIT_FOREVER)

    _connect(calendar, loop)

    guest.acks(2)
    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_001_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_400)
    guest.acks(2)
    assert [timer.when_us for timer in loop.pending()] == [5_000]


def test_virtio_notification_after_a_run_uses_the_next_microsecond(
    calendar, loop, guest
) -> None:
    requests = []

    def notify():
        if devices.has_notifications:
            devices.has_notifications = False
            devices.notifications_pending = True
            requests.append(guest.send(_Op.GET))

    def service(readable, writable):
        if readable:
            devices.notifications_pending = False

    devices = SimpleNamespace(
        read_fds=(),
        transport_read_fds=(),
        write_fds=(),
        has_notifications=False,
        notifications_pending=False,
        service=service,
        flush_notifications=notify,
    )
    guest.send(_Op.REQUEST, 2_000_768)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    _connect(calendar, loop, devices)
    guest.acks(2)

    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_us = 2_000
    (turn,) = loop.pending()
    turn.fire()
    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_001_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_768)
    assert guest.acks(1) == [wait]

    devices.has_notifications = True
    calendar.devices_changed()
    (io_ready,) = loop.pending()
    io_ready.fire()
    assert requests == []
    (notification,) = loop.pending()
    assert notification.when_us == 2_001

    loop.now_us = 2_001
    notification.fire()
    (get,) = requests
    assert guest.receive() == (_Op.ACK, get, 2_001_000)
    assert loop.pending() == []


def test_guest_runs_free_until_the_controller_next_acts(calendar, loop, guest) -> None:
    loop.now_us, loop.work_us = 2_000, 2_500
    guest.send(_Op.REQUEST, 2_000_999)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    guest.send(_Op.ACK)
    guest.send(_Op.ACK)
    guest.send(_Op.REQUEST, 2_500_000)
    guest.send(_Op.WAIT, _WAIT_FOREVER)

    _connect(calendar, loop)

    guest.acks(2)
    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_500_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_999)
    guest.acks(2)
    assert [timer.when_us for timer in loop.pending()] == [2_500]


def test_update_ahead_holds_the_guest_until_simulation_time_reaches_it(
    calendar, loop, guest
) -> None:
    loop.now_us, loop.work_us = 2_000, 2_500
    guest.send(_Op.REQUEST, 2_000_400)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    guest.send(_Op.ACK)
    guest.send(_Op.ACK)
    update = guest.send(_Op.UPDATE, 2_300_400)

    scheduler = _connect(calendar, loop)

    guest.acks(2)
    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_500_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_400)
    (hold,) = loop.pending()
    assert hold.when_us == 2_300
    # The held guest gets no other turn, and no ACK yet.
    scheduler.io_ready()
    assert loop.pending() == [hold]
    assert not select.select([guest.sock], [], [], 0)[0]

    guest.send(_Op.ACK)
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
    loop.now_us = 2_300
    hold.fire()

    assert guest.receive() == (_Op.FREE_UNTIL, 3, 2_301_000)
    assert guest.acks(2) == [update, wait]
    assert loop.pending() == []


def test_update_in_the_current_microsecond_shrinks_the_limit_at_once(
    calendar, loop, guest
) -> None:
    loop.now_us, loop.work_us = 2_000, 2_500
    guest.send(_Op.REQUEST, 2_000_400)
    guest.send(_Op.WAIT, _WAIT_FOREVER)
    guest.send(_Op.ACK)
    guest.send(_Op.ACK)
    update = guest.send(_Op.UPDATE, 2_000_700)
    guest.send(_Op.ACK)
    wait = guest.send(_Op.WAIT, _WAIT_FOREVER)

    _connect(calendar, loop)

    guest.acks(2)
    assert guest.receive() == (_Op.FREE_UNTIL, 1, 2_500_000)
    assert guest.receive() == (_Op.RUN, 2, 2_000_400)
    assert guest.receive() == (_Op.FREE_UNTIL, 3, 2_001_000)
    assert guest.acks(2) == [update, wait]
    assert loop.pending() == []


@pytest.mark.parametrize("deadline_us", [2_000, 2**33 * 1_000_000 + 7])
def test_two_guests_due_in_one_microsecond_run_one_at_a_time(
    tmp_path, monkeypatch, deadline_us
) -> None:
    monkeypatch.setattr(scheduler_module, "UML_TIMEOUT", 1)
    clock = FakeClock()
    clock.now_us = deadline_us - 2
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        runner.run(_run_two_guests(tmp_path, deadline_us))


async def _run_two_guests(tmp_path: Path, deadline_us: int) -> None:
    loop = asyncio.get_running_loop()
    guests = {}

    with ExitStack() as resources:
        for order, fraction_ns in ((1, 400), (0, 900)):
            target_ns = deadline_us * 1_000 + fraction_ns
            calendar = TimeTravelCalendar(tmp_path / f"{order}.tt")
            calendar.listen()
            resources.callback(calendar.close)
            guest = _Guest(calendar.path)
            resources.callback(guest.close)
            guest.sock.settimeout(1)
            request = guest.send(_Op.REQUEST, target_ns)
            wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
            scheduler = TimeTravelScheduler(loop, calendar)
            resources.callback(scheduler.stop)
            calendar.connect(
                loop,
                now_ns=scheduler.now_ns,
                alive=lambda: True,
                on_ready=scheduler.io_ready,
            )
            scheduler.start()
            assert guest.acks(2) == [request, wait]
            guests[guest.sock] = (guest, target_ns)

        def exchange_turns() -> None:
            ready, _, _ = select.select(list(guests), [], [], 1)
            (first_sock,) = ready
            (second_sock,) = (sock for sock in guests if sock is not first_sock)

            for sock in (first_sock, second_sock):
                guest, target_ns = guests[sock]
                assert guest.receive() == (_Op.FREE_UNTIL, 1, (deadline_us + 1) * 1_000)
                assert guest.receive() == (_Op.RUN, 2, target_ns)
                get = guest.send(_Op.GET)
                assert guest.receive() == (_Op.ACK, get, target_ns)
                assert loop.now_us == deadline_us
                if sock is first_sock:
                    # Keep the first guest running long enough to detect another grant.
                    assert not select.select([second_sock], [], [], 0.05)[0]
                wait = guest.send(_Op.WAIT, _WAIT_FOREVER)
                assert guest.acks(1) == [wait]

        await asyncio.to_thread(exchange_turns)
