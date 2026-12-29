# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller-thread ownership, deferred HCI delivery and worker lifecycle."""

import asyncio
import json
import select
import socket
import struct
from contextlib import suppress
from pathlib import Path
from threading import Event, Thread, get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs2g4phy import PhyEndpoint
from bsclock import AsyncioSimulationEventLoop

from bscontroller import HostPort
from bscontroller.config import ControllerConfig
from bscontroller.hci.backend import RadioBackend
from bscontroller.hci.controller import Controller
from bscontroller.radio.babblesim import BabbleSimRadio
from bscontroller.runtime.worker import (
    DEFAULT_INBOX_POLL_US,
    RadioController,
)

ENDPOINT = PhyEndpoint(0, Path('/unused'))


class RadioClock:
    """A stand-in for the radio clock: grants every target at once."""

    def __init__(self, radio):
        self.radio = radio

    @property
    def now_us(self):
        return self.radio.now_us

    def advance_to_us(self, target_us):
        self.radio.now_us = target_us
        return target_us


def stub_radio(**members):
    """A radio stub with the members the worker uses before running the link."""
    radio = SimpleNamespace(
        now_us=0,
        connect=Mock(),
        synchronize=Mock(),
        attach_loop=Mock(),
        close=Mock(),
        settle=lambda: asyncio.sleep(0),
    )
    radio.clock = RadioClock(radio)
    vars(radio).update(members)
    return radio


def use_radio(monkeypatch, radio):
    monkeypatch.setattr(
        'bscontroller.runtime.worker.BabbleSimRadio', lambda *, blocking: radio
    )


async def exited(worker, timeout=5):
    await asyncio.to_thread(worker._thread.join, timeout)
    assert not worker._thread.is_alive()


RESET = bytes.fromhex('01030c00')
RESET_COMPLETE = bytes.fromhex('040e0401030c00')


@pytest.mark.asyncio
async def test_host_connection_revokes_both_directions_when_detached():
    controller = Controller('test', backend=RadioBackend(stub_radio()))
    port = HostPort(controller)
    first, second = Mock(), Mock()
    old = port.attach(first)
    with pytest.raises(RuntimeError, match='already has a Host'):
        port.attach(second)

    old.on_packet(RESET)
    old.close()
    current = port.attach(second)
    old.close()
    with pytest.raises(RuntimeError, match='closed'):
        old.on_packet(RESET)
    current.on_packet(RESET)
    await asyncio.sleep(0)

    first.on_packet.assert_not_called()
    second.on_packet.assert_called_once_with(RESET_COMPLETE)
    current.close()


async def reset(connection, events):
    """Send Reset from an in-thread Host; return the event it gets."""
    connection.on_packet(RESET)
    return await events.get()


async def host(worker, delivered):
    """Attach an in-thread Host that records each event, then send Reset.

    Return its connection and event queue, which stay on the Controller's
    loop, and the event.
    """
    events = asyncio.Queue()

    def on_packet(packet):
        delivered.append((get_ident(), packet))
        events.put_nowait(packet)

    connection = (await worker.host_port()).attach(SimpleNamespace(on_packet=on_packet))
    return connection, events, await reset(connection, events)


@pytest.mark.asyncio
@pytest.mark.parametrize('inbox_poll_us', [1000, 250])
@pytest.mark.parametrize('capture', [False, True], ids=['without-snoop', 'with-snoop'])
async def test_in_thread_host_runs_hci_on_the_controller_thread(
    monkeypatch, inbox_poll_us, tmp_path, capture
):
    """Verify that a Host started with ``call()`` runs on the Controller thread, that
    its HCI is handled at once at the current simulation time, that a message from
    another thread waits for the next PHY grant, and that both directions reach the
    BTSnoop capture.
    """
    host_thread = get_ident()
    synchronized, entered = Event(), Event()
    read, write = socket.socketpair()
    read.setblocking(False)
    handled, delivered = [], []

    async def advance(target):
        # Like BabbleSimRadio, wait up to the loop's next timer at most.
        loop = asyncio.get_running_loop()
        deadline = await loop.run_due_now()
        target = target if deadline is None else min(target, deadline)
        entered.set()
        # Like the PHY, block the thread until the grant.
        assert select.select([read], [], [], 5)[0]
        assert read.recv(1) == b'a'
        radio.now_us = target
        return target

    radio = stub_radio(
        advance_toward_us=advance, synchronize=lambda *, stop: synchronized.wait(5)
    )
    use_radio(monkeypatch, radio)
    original = Controller.on_packet

    def on_packet(controller, packet):
        handled.append((get_ident(), radio.now_us))
        original(controller, packet)

    monkeypatch.setattr(Controller, 'on_packet', on_packet)
    path = tmp_path / 'hci.snoop'
    worker = RadioController(
        'test', inbox_poll_us=inbox_poll_us, hci_snoop_file=path if capture else None
    )
    try:
        worker.start(ENDPOINT)
        attached = worker.call(host, worker, delivered)
        synchronized.set()
        connection, events, event = await asyncio.wait_for(attached, 5)
        assert event == RESET_COMPLETE
        worker_thread = worker._thread.ident
        assert handled == [(worker_thread, 0)]
        assert delivered == [(worker_thread, RESET_COMPLETE)]
        assert worker_thread != host_thread
        assert await asyncio.to_thread(entered.wait, 5)
        assert worker._loop.max_idle_step_us == inbox_poll_us
        second = worker.call(reset, connection, events)
        await asyncio.sleep(0.05)
        assert len(handled) == 1
        write.sendall(b'a')
        assert await asyncio.wait_for(second, 5) == RESET_COMPLETE
        running = worker.call(asyncio.Event().wait)
        assert handled[1] == (worker_thread, inbox_poll_us)
        expected = bytes.fromhex('6274736e6f6f700000000001000003ea')
        for time_us in (0, inbox_poll_us):
            for direction, packet in enumerate((RESET, RESET_COMPLETE)):
                # Flag bit 0 is the direction; bit 1 marks commands and events.
                expected += struct.pack(
                    '>IIIIQ',
                    len(packet),
                    len(packet),
                    direction | 0x02,
                    0,
                    0x00DCDDB30F2F8000 + time_us,
                )
                expected += packet
    finally:
        # Stop, then release the radio's last grant, as the other
        # participants do.
        worker.stop()
        write.sendall(b'a')
        worker.close()
        read.close()
        write.close()
    assert not worker._thread.is_alive()
    radio.close.assert_called_once()
    if capture:
        assert path.read_bytes() == expected
    else:
        assert not path.exists()
    with pytest.raises(RuntimeError, match='Controller stopped'):
        await running


def test_worker_reads_other_threads_every_100_ms_by_default():
    assert RadioController('a').inbox_poll_us == DEFAULT_INBOX_POLL_US == 100_000


@pytest.mark.parametrize('start_us', [0, (2**33 * 1_000_000) + 6])
def test_worker_reads_its_inbox_at_each_multiple_of_the_period(start_us):
    """The Controller reads its inbox at its sync points, each multiple of
    ``inbox_poll_us``.
    """

    period = 7
    first_sync = (start_us // period + 1) * period

    class Clock:
        now_us = start_us

        def advance_to_us(self, target_us):
            self.now_us = target_us + 3 if self.now_us == start_us else target_us
            return self.now_us

    worker = RadioController('a', inbox_poll_us=period)
    reads = []

    async def poll():
        loop = asyncio.get_running_loop()
        done = loop.create_future()

        def read():
            reads.append(loop.now_us)
            if len(reads) == 3:
                done.set_result(None)

        worker._read_inbox = read
        task = asyncio.create_task(worker._poll_inbox())
        await done
        task.cancel()

    with asyncio.Runner(
        loop_factory=lambda: AsyncioSimulationEventLoop(Clock(), 10_000)
    ) as r:
        r.run(poll())
    assert reads == [first_sync + 3, first_sync + period, first_sync + 2 * period]


@pytest.mark.asyncio
async def test_deferred_hci_notifications_precede_next_phy_request(monkeypatch):
    """Verify that a command from an in-thread Host that starts before the first grant,
    and the notification it schedules, both execute in order before the worker's first
    PHY wait begins.
    """
    entered, synchronized = Event(), Event()
    events = []

    def on_packet(controller, packet):
        events.append('command')
        asyncio.get_running_loop().call_soon(events.append, 'notification')

    async def advance(target):
        loop = asyncio.get_running_loop()
        await loop.run_due_now()
        assert events == ['command', 'notification']
        entered.set()
        await asyncio.Future()

    use_radio(
        monkeypatch,
        stub_radio(
            advance_toward_us=advance, synchronize=lambda *, stop: synchronized.wait(5)
        ),
    )
    monkeypatch.setattr(Controller, 'on_packet', on_packet)
    worker = RadioController('test')

    async def send_reset():
        port = await worker.host_port()
        port.attach(Mock()).on_packet(RESET)

    try:
        worker.start(ENDPOINT)
        sent = worker.call(send_reset)
        synchronized.set()
        await asyncio.wait_for(sent, 5)
        assert await asyncio.to_thread(entered.wait, 5)
    finally:
        worker.close()


def test_worker_start_failure_is_reported_and_thread_joined(monkeypatch):
    """A radio connect failure at start is reported and the thread is joined."""
    radio = stub_radio(connect=Mock(side_effect=RuntimeError('broken radio')))
    use_radio(monkeypatch, radio)
    worker = RadioController('test')
    with pytest.raises(RuntimeError, match='broken radio'):
        worker.start(ENDPOINT)
    with pytest.raises(RuntimeError, match='broken radio'):
        worker.close()
    assert not worker._thread.is_alive()
    radio.close.assert_called_once()


@pytest.mark.asyncio
async def test_snoop_open_failure_releases_radio_and_worker(monkeypatch, tmp_path):
    """A snoop open failure releases the radio and is reported by close."""
    radio = stub_radio()
    use_radio(monkeypatch, radio)
    worker = RadioController('test', hci_snoop_file=tmp_path)
    worker.start(ENDPOINT)
    await exited(worker)
    with pytest.raises(IsADirectoryError):
        worker.close()
    assert not worker._thread.is_alive()
    radio.close.assert_called_once()


@pytest.mark.asyncio
async def test_worker_runtime_failure_is_reported_when_closed(monkeypatch):
    """Verify that an exception raised by ``advance_toward_us`` after a successful start
    terminates the worker and is reported as an ExceptionGroup when the worker is
    closed, with the thread joined and radio closed.
    """

    async def advance(target):
        raise RuntimeError('radio failed after startup')

    radio = stub_radio(advance_toward_us=advance)
    use_radio(monkeypatch, radio)
    worker = RadioController('test')
    try:
        worker.start(ENDPOINT)
        await exited(worker)
    finally:
        with pytest.raises(ExceptionGroup, match='unhandled errors') as error:
            worker.close()
    assert str(error.value.exceptions[0]) == 'radio failed after startup'
    assert not worker._thread.is_alive()
    radio.close.assert_called_once()


def test_close_stops_a_connecting_worker(monkeypatch):
    """Verify that ``close`` interrupts the PHY connection, joins the thread and closes
    the radio.
    """
    connecting = Event()

    def connect(endpoint, *, stop):
        connecting.set()
        assert stop.wait(5)
        raise InterruptedError('connection stopped')

    radio = stub_radio(connect=connect)
    use_radio(monkeypatch, radio)
    worker = RadioController('test')

    def start():
        with suppress(Exception):
            worker.start(ENDPOINT)

    Thread(target=start).start()
    assert connecting.wait(5)
    worker.close()
    assert not worker._thread.is_alive()
    radio.close.assert_called_once()


def test_close_interrupts_the_first_grant(monkeypatch):
    """Verify that the blocking first grant watches the worker's stop event, so
    ``close`` ends it although no other participant ever joins.
    """
    synchronizing = Event()

    def synchronize(*, stop):
        synchronizing.set()
        assert stop.wait(5)
        raise InterruptedError('the first grant stopped')

    radio = stub_radio(synchronize=synchronize)
    use_radio(monkeypatch, radio)
    worker = RadioController('test')
    worker.start(ENDPOINT)
    assert synchronizing.wait(5)
    worker.close()
    assert not worker._thread.is_alive()
    radio.close.assert_called_once()


def test_worker_step_must_be_positive():
    """The worker rejects a non-positive maximum step."""
    with pytest.raises(ValueError, match='positive'):
        RadioController('test', inbox_poll_us=0)


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['ack', 'cancel', 'disconnect'])
async def test_startup_barrier_gates_hci_and_releases_resources(
    monkeypatch, blocking_endpoints, outcome
):
    """Verify that during the first PHY wait the worker accepts a Host started with
    ``call()`` but handles its HCI only once the PHY acknowledges, and that on ack,
    cancel or disconnect it always releases its resources.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    radio.connect = Mock()
    use_radio(monkeypatch, radio)
    handled = []
    delivered = Event()
    original = Controller.on_packet

    def on_packet(controller, packet):
        assert device.blocking
        handled.append(radio.now_us)
        original(controller, packet)
        delivered.set()

    monkeypatch.setattr(Controller, 'on_packet', on_packet)
    worker = RadioController('test')

    async def send_reset():
        link = await worker.host_port()
        link.attach(Mock()).on_packet(RESET)

    try:
        # Startup must let the caller start the other PHY participants, even
        # while this worker is waiting for its first grant.
        worker.start(ENDPOINT)
        request = await asyncio.wait_for(phy.receive(12), 5)
        assert request == struct.pack('=IQ', 0x01, 0)
        sent = worker.call(send_reset)
        assert handled == []
        if outcome == 'ack':
            await phy.send(struct.pack('=I', 0x81))
            assert await asyncio.to_thread(delivered.wait, 5)
            assert handled == [0]
            # Stop, then release PHY time: grant the wait in flight.
            request = await asyncio.wait_for(phy.receive(12), 5)
            assert request[:4] == struct.pack('=I', 0x01)
            worker.stop()
            await phy.send(struct.pack('=I', 0x81))
        elif outcome == 'disconnect':
            await phy.send(struct.pack('=I', 0xFFFF))
            await exited(worker)
            with pytest.raises(RuntimeError, match='PHY disconnected'):
                worker.close()
    finally:
        if outcome != 'disconnect':
            worker.close()
    assert not worker._thread.is_alive()
    if outcome == 'ack':
        await sent
    else:
        assert handled == []
        with pytest.raises(RuntimeError, match='Controller stopped'):
            await sent


async def test_worker_selects_its_config_entry_by_name(tmp_path):
    """A worker given a shared configuration uses the entry for its own name."""
    document = {
        'controllers': {'hci0': {'maxConnections': 1}, 'hci1': {'maxConnections': 5}}
    }
    path = tmp_path / 'bsc.json'
    path.write_text(json.dumps(document))
    explicit = ControllerConfig(max_connections=9)
    assert RadioController('hci0', config=path).config.max_connections == 1
    assert RadioController('hci1', config=document).config.max_connections == 5
    assert RadioController('hci0', config=explicit).config is explicit
