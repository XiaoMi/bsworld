# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BabbleSim FIFO registration, radio exchanges, and clock advancement."""

import asyncio
import fcntl
import os
import select
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from struct import pack

import pytest

from bs2g4phy import NEVER, Modulation, PhyConnection, RxStatus
from bs2g4phy.protocol import (
    DISCONNECT,
    HEADER,
    TIME,
    WAIT,
    WAIT_END,
)

WIRE_NEVER = 0xFFFFFFFFFFFFFFFF


async def assert_request(phy, expected):
    assert await phy.receive(len(expected)) == expected
    with pytest.raises(BlockingIOError):
        os.read(phy.read_fd, 1)


def test_failed_blocking_wait_cannot_reuse_a_late_ack(endpoints):
    """A timed-out blocking wait disconnects and cannot reuse a late ack."""
    device, phy = endpoints
    with pytest.raises(TimeoutError, match='waiting for BabbleSim PHY'):
        device.wait_sync(1000, 0)
    assert device.read_fd is None and device.write_fd is None and not device._busy
    with pytest.raises(RuntimeError, match='not connected'):
        device.wait_sync(0, 5)
    assert os.read(phy.read_fd, 64) == (
        HEADER.pack(WAIT) + TIME.pack(1000) + HEADER.pack(DISCONNECT)
    )


async def test_wait_packet_and_fragmented_ack(endpoints):
    """An async wait sends one WAIT and accepts a byte-fragmented ack."""
    device, phy = endpoints

    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(device.wait(1234))
        await assert_request(phy, pack('=IQ', 0x01, 1234))
        for byte in pack('=I', 0x81):
            await phy.send(bytes([byte]))
            await asyncio.sleep(0)
    assert pending.done()


async def test_wait_sync_handles_fragmented_ack(endpoints):
    """``wait_sync`` also reassembles a fragmented ack."""
    device, phy = endpoints

    async def respond():
        await assert_request(phy, pack('=IQ', 0x01, 1234))
        for byte in pack('=I', 0x81):
            await phy.send(bytes([byte]))
            await asyncio.sleep(0)

    await asyncio.gather(asyncio.to_thread(device.wait_sync, 1234, 5), respond())


def test_wait_sync_has_wall_watchdog_and_releases_request_state(endpoints):
    """``wait_sync`` times out on wall time and clears busy state."""
    device, _ = endpoints
    with pytest.raises(TimeoutError, match='waiting for BabbleSim'):
        device.wait_sync(1234, 0.01)
    assert not device._busy


@pytest.mark.parametrize('header', [DISCONNECT, 0x1234])
def test_wait_sync_rejects_disconnect_or_invalid_ack(endpoints, header):
    """Verify ``wait_sync`` raises when the PHY responds with a DISCONNECT or an
    unrecognized header instead of WAIT_END.
    """
    device, phy = endpoints
    os.write(phy.write_fd, HEADER.pack(header))
    with pytest.raises(RuntimeError):
        device.wait_sync(1234, 5)


@pytest.mark.skipif(not hasattr(os, 'pipe2'), reason='FIFO tests require os.pipe2')
def test_wait_sync_detects_eof(tmp_path):
    """``wait_sync`` detects PHY EOF as a disconnection."""
    request_read, request_write = os.pipe2(os.O_NONBLOCK)
    response_read, response_write = os.pipe2(os.O_NONBLOCK)
    device = PhyConnection(tmp_path, 0)
    device.write_fd, device.read_fd = request_write, response_read
    os.close(response_write)
    try:
        with pytest.raises(RuntimeError, match='disconnected'):
            device.wait_sync(1234, 5)
    finally:
        for fd in (request_read, request_write, response_read):
            os.close(fd)


async def test_pending_request_does_not_block_loop_and_rejects_overlap(endpoints):
    """A pending wait leaves the loop free but rejects a second request."""
    device, phy = endpoints
    pending = asyncio.create_task(device.wait(100))
    assert await phy.receive(12) == HEADER.pack(WAIT) + TIME.pack(100)
    assert not pending.done()
    with pytest.raises(RuntimeError, match='one pending request'):
        await device.wait(200)
    await phy.send(HEADER.pack(WAIT_END))
    await pending


@pytest.mark.parametrize('endpoints', [True], indirect=True)
async def test_blocking_connection_waits_for_the_phy_on_the_thread(endpoints):
    """Verify that with ``blocking`` set, a wait blocks the thread until the PHY
    answers, so no other work on the loop runs meanwhile; this is what keeps simulation
    time still on a loop whose clock is the device.
    """
    device, phy = endpoints
    events = []

    def respond():
        assert select.select([phy.read_fd], [], [], 5)[0]
        assert os.read(phy.read_fd, 12) == HEADER.pack(WAIT) + TIME.pack(100)
        time.sleep(0.05)
        os.write(phy.write_fd, HEADER.pack(WAIT_END))

    asyncio.get_running_loop().call_soon(events.append, 'callback')
    responder = threading.Thread(target=respond)
    responder.start()
    try:
        await device.wait(100)
        events.append('granted')
    finally:
        responder.join(5)
    await asyncio.sleep(0)
    assert events == ['granted', 'callback']


async def test_recheck_time_needs_reevaluate(endpoints):
    """A recheck time without ``reevaluate`` is rejected before any FIFO access."""
    device, phy = endpoints
    with pytest.raises(ValueError, match='needs reevaluate'):
        async with device.request(recheck_us=60):
            pass
    assert not device._busy
    with pytest.raises(BlockingIOError):
        os.read(phy.read_fd, 1)


async def test_nonblocking_request_refuses_a_simulation_time_loop(
    endpoints, monkeypatch
):
    """A nonblocking request refuses a loop marked ``uses_simulation_time``."""
    device, phy = endpoints
    monkeypatch.setattr(
        asyncio.get_running_loop(), 'uses_simulation_time', True, raising=False
    )
    with pytest.raises(RuntimeError, match='needs a wall-clock loop'):
        await device.wait(100)
    assert not device._busy
    with pytest.raises(BlockingIOError):
        os.read(phy.read_fd, 1)


async def test_cancelled_wait_disconnects_before_a_late_ack(endpoints):
    """Cancellation after writing WAIT prevents another request on the FIFO."""
    device, phy = endpoints
    pending = asyncio.create_task(device.wait(100))
    assert await asyncio.wait_for(phy.receive(12), 1) == (
        HEADER.pack(WAIT) + TIME.pack(100)
    )
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    assert await phy.receive(HEADER.size) == HEADER.pack(DISCONNECT)
    with pytest.raises(BrokenPipeError):
        await phy.send(HEADER.pack(WAIT_END))
    with pytest.raises(RuntimeError, match='not connected'):
        await device.wait(200)
    assert os.read(phy.read_fd, 1) == b''


async def test_unanswered_wait_times_out_and_disconnects(endpoints):
    device, phy = endpoints
    pending = asyncio.create_task(device.wait(100, timeout=0.02))
    assert await phy.receive(12) == HEADER.pack(WAIT) + TIME.pack(100)

    with pytest.raises(TimeoutError, match='timed out waiting for BabbleSim PHY'):
        await pending

    assert await phy.receive(HEADER.size) == HEADER.pack(DISCONNECT)
    assert device.read_fd is None and device.write_fd is None


async def test_cancelled_partial_write_closes_fifo_without_a_header(endpoints):
    """A partial request ends with EOF rather than a header in its payload."""
    device, phy = endpoints
    capacity = fcntl.fcntl(device.write_fd, fcntl.F_GETPIPE_SZ)
    data = b'\xa5' * (capacity + 1)

    async def send():
        async with device.request():
            await device.send(data)

    pending = asyncio.create_task(send())
    assert await asyncio.wait_for(phy.receive(1), 1) == data[:1]
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    assert os.read(phy.read_fd, len(data)) == data[1:capacity]
    assert os.read(phy.read_fd, 1) == b''


@pytest.mark.parametrize('coding', [None, 8], ids=['v1', 'v2'])
async def test_transmit_frame_sends_complete_request_and_reads_completion(
    endpoints, coding
):
    """TX sends the native request and payload and returns the PHY's last tick."""
    device, phy = endpoints
    payload = bytes.fromhex('0123a456')
    address = 0x8E89BED6
    if coding is None:
        modulation = Modulation.LE_2M
        request = pack(
            '=IQQQQIHhhH',
            0x02,
            123,
            198,
            WIRE_NEVER,
            WIRE_NEVER,
            address,
            0x20,
            1152,  # Carrier offset in Q8 MHz.
            -896,  # Transmit power in Q8 dBm.
            4,
        )
    else:
        modulation = Modulation.LE_CODED
        request = pack(
            '=IQQQQQQQHhhHH',
            0x22,
            123,
            198,
            123,
            198,
            address,
            WIRE_NEVER,
            WIRE_NEVER,
            0x50,
            1152,
            -896,
            8,
            4,
        )

    async def transmit():
        async with device.request():
            return await device.transmit_frame(
                payload,
                start_us=123,
                end_us=199,
                address=address,
                modulation=modulation,
                frequency_mhz=2404.5,
                power_dbm=-3.5,
                coding=coding,
            )

    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(transmit())
        await assert_request(phy, request + payload)
        assert not pending.done()
        await phy.send(pack('=IQ', 0x100, 197))
    assert pending.result() == 197


@pytest.mark.parametrize(
    'version,prelocked,reject',
    [
        pytest.param(1, False, False, id='v1'),
        pytest.param(2, False, False, id='v2'),
        pytest.param(2, True, False, id='v2-prelocked'),
        pytest.param(1, False, True, id='v1-rejected'),
        pytest.param(2, False, True, id='v2-rejected'),
    ],
)
async def test_receive_frame_exchanges_wire_messages(
    endpoints, version, prelocked, reject
):
    """Check the request bytes, the address decision, and the returned RX metadata."""
    device, phy = endpoints
    payload = b'12345'
    address = 0x8E89BED6
    addresses = []
    limit = 4 if reject else 5
    rssi = -42 * 65536
    if version == 1:
        modulation, bitrate = Modulation.LE_1M, 1_000_000
        request = pack(
            '=IQIIHhhHHHHIQQ',
            0x11,
            11,
            189,
            address,
            0x10,
            1152,
            0,
            2,
            0,
            40,
            16,
            1_000_000,
            170,
            WIRE_NEVER,
        )
        found = pack('=IHHQQi', 0x102, 5, 5, 45, 47, rssi)
        complete = pack('=IHHQQi', 0x103, 1, 5, 45, 99, rssi)
        accept = pack('=I', 0x12)
    else:
        modulation, bitrate = Modulation.LE_CODED, 125_000
        request = pack(
            '=IQQQIIIHhhHHHHHHBBB',
            0x31,
            11,
            170,
            WIRE_NEVER,
            1 if prelocked else 189,
            0xFFFFFFFF,  # Follow the transmitter's duration.
            125_000,
            0x50,
            1152,
            0,
            8,
            0 if prelocked else 40,
            16,
            0,
            0xFFFF if prelocked else 2,
            0 if prelocked else 0xFFFF,
            int(prelocked),
            0,
            int(not prelocked),
        )
        if not prelocked:
            request += pack('=Q', address)
        found = pack('=IQQQHiHH', 0x112, 45, 47, address, 8, rssi, 5, 5)
        complete = pack('=IQQQHiHH', 0x113, 45, 99, address, 8, rssi, 1, 5)
        accept = pack('=IQQ', 0x16, 170, WIRE_NEVER)
    options = dict(
        start_us=11,
        until_us=200,
        deadline_us=170,
        address=address,
        modulation=modulation,
        frequency_mhz=2404.5,
        sync_us=0 if prelocked else 40,
        header_us=16,
        bitrate=bitrate,
    )

    async def receive():
        async with device.request():
            if version == 1:
                return await device.receive_frame(
                    **options, packet_size=(2, limit), on_address=addresses.append
                )
            return await device.receive_frame_v2(
                **options, coding=8, prelocked=prelocked, max_packet_size=limit
            )

    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(receive())
        await assert_request(phy, request)
        await phy.send(found + payload)
        await assert_request(phy, pack('=I', 0x13) if reject else accept)
        if not reject:
            await phy.send(complete)

    result = pending.result()
    assert (result.size, result.address_us, result.rssi_dbm) == (5, 45, -42.0)
    assert addresses == ([47] if version == 1 else [])
    if reject:
        assert isinstance(result.status, RxStatus)
        assert (result.packet, result.status, result.last_us) == (
            b'',
            RxStatus.IN_PROGRESS,
            47,
        )
        async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
            follow_up = tasks.create_task(device.wait(100))
            await assert_request(phy, pack('=IQ', 0x01, 100))
            await phy.send(pack('=I', 0x81))
        assert follow_up.done()
    else:
        assert isinstance(result.status, RxStatus)
        assert (result.packet, result.status, result.last_us) == (
            payload,
            RxStatus.OK,
            99,
        )


def _reevaluations(*answers):
    calls = []
    replies = iter(answers)

    async def reevaluate(now_us, abort_us):
        calls.append((now_us, abort_us))
        return next(replies)

    return reevaluate, calls


ABORT_REEVAL_MESSAGE = pack('=I', 0x101)


def _abort_response(abort_us, recheck_us):
    return pack('=IQQ', 0x15, abort_us, recheck_us)


async def test_receive_frame_answers_abort_reevaluations_until_it_ends(endpoints):
    """Verify that a reception admitted with ``reevaluate`` asks the PHY to pause at the
    recheck, answers each ABORT_REEVAL with the callback's new abort and recheck, and
    ends when the PHY reports the aborted search.
    """
    device, phy = endpoints
    recheck_us = 60
    reevaluate, calls = _reevaluations((170, 80), (80, WIRE_NEVER))
    os.write(
        phy.write_fd,
        ABORT_REEVAL_MESSAGE * 2 + pack('=IHHQQi', 0x103, 4, 0, 0, 80, 0),
    )
    async with asyncio.timeout(1):
        async with device.request(recheck_us=recheck_us, reevaluate=reevaluate):
            result = await device.receive_frame(
                start_us=11,
                until_us=200,
                deadline_us=170,
                address=0x8E89BED6,
                modulation=Modulation.LE_1M,
                frequency_mhz=2402,
                sync_us=40,
                header_us=16,
                bitrate=1_000_000,
                packet_size=(2, 5),
                on_address=lambda _: None,
            )
    request = pack(
        '=IQIIHhhHHHHIQQ',
        0x11,
        11,
        189,
        0x8E89BED6,
        0x10,
        512,
        0,
        2,
        0,
        40,
        16,
        1_000_000,
        170,
        60,
    )
    sent = request + _abort_response(170, 80) + _abort_response(80, WIRE_NEVER)
    assert os.read(phy.read_fd, 1024) == sent
    assert calls == [(60, 170), (80, 170)]
    assert (result.status, result.last_us) == (RxStatus.NO_SYNC, 80)


async def test_transmit_frame_recheck_starts_no_earlier_than_the_frame(endpoints):
    """Verify that a recheck earlier than the transmission start is sent as the start
    time, and that a reevaluation during the TX is answered before TX_END.
    """
    device, phy = endpoints
    recheck_us = 100
    reevaluate, calls = _reevaluations((WIRE_NEVER, WIRE_NEVER))
    os.write(phy.write_fd, ABORT_REEVAL_MESSAGE + pack('=IQ', 0x100, 197))
    async with asyncio.timeout(1):
        async with device.request(recheck_us=recheck_us, reevaluate=reevaluate):
            last_us = await device.transmit_frame(
                b'ab',
                start_us=123,
                end_us=199,
                address=0x8E89BED6,
                modulation=Modulation.LE_1M,
                frequency_mhz=2402,
                power_dbm=0,
            )
    request = pack(
        '=IQQQQIHhhH', 0x02, 123, 198, WIRE_NEVER, 123, 0x8E89BED6, 0x10, 512, 0, 2
    )
    sent = request + b'ab' + _abort_response(WIRE_NEVER, WIRE_NEVER)
    assert os.read(phy.read_fd, 1024) == sent
    assert calls == [(123, WIRE_NEVER)]
    assert last_us == 197


def test_a_new_connection_has_no_abort(tmp_path):
    """``abort_us`` is ``NEVER`` before the first request."""
    assert PhyConnection(tmp_path, 0).abort_us == NEVER


async def test_an_abort_at_a_pause_ends_the_requests_later_frames(endpoints):
    """Verify that the abort a pause answers stays in effect for the rest of the
    request: ``abort_us`` reports it, and a frame operation that would start at or after
    it is refused before it reaches the PHY.
    """
    device, phy = endpoints
    reevaluate, calls = _reevaluations((150, WIRE_NEVER))
    os.write(phy.write_fd, ABORT_REEVAL_MESSAGE + pack('=IQ', 0x100, 150))
    frame = {
        'end_us': 199,
        'address': 0x8E89BED6,
        'modulation': Modulation.LE_1M,
        'frequency_mhz': 2402,
        'power_dbm': 0,
    }
    async with asyncio.timeout(1):
        async with device.request(recheck_us=150, reevaluate=reevaluate):
            await device.transmit_frame(b'ab', start_us=123, **frame)
            assert device.abort_us == 150
            sent = os.read(phy.read_fd, 1024)
            with pytest.raises(ValueError, match='aborted at 150'):
                await device.transmit_frame(b'cd', start_us=200, **frame)
    assert calls == [(150, WIRE_NEVER)]
    assert sent.endswith(_abort_response(150, WIRE_NEVER))
    assert device.abort_us == WIRE_NEVER


async def test_receive_frame_v2_continues_with_the_reevaluated_recheck(endpoints):
    """A v2 continuation carries the abort and recheck the device last chose."""
    device, phy = endpoints
    recheck_us = 60
    reevaluate, _ = _reevaluations((170, 90))
    os.write(
        phy.write_fd,
        ABORT_REEVAL_MESSAGE
        + pack('=IQQQHiHH', 0x112, 45, 47, 0x8E89BED6, 8, 0, 5, 5)
        + b'12345'
        + pack('=IQQQHiHH', 0x113, 45, 99, 0x8E89BED6, 8, 0, 1, 5),
    )
    async with asyncio.timeout(1):
        async with device.request(recheck_us=recheck_us, reevaluate=reevaluate):
            result = await device.receive_frame_v2(
                start_us=11,
                until_us=200,
                deadline_us=170,
                address=0x8E89BED6,
                modulation=Modulation.LE_CODED,
                frequency_mhz=2402,
                sync_us=40,
                header_us=16,
                bitrate=125_000,
                coding=8,
                prelocked=False,
                max_packet_size=5,
            )
    sent = os.read(phy.read_fd, 1024)
    assert sent.endswith(_abort_response(170, 90) + pack('=IQQ', 0x16, 170, 90))
    assert (result.packet, result.last_us) == (b'12345', 99)


async def test_cancelled_reevaluation_aborts_before_disconnecting(endpoints):
    """Verify the device never leaves the PHY waiting for an abort answer. It aborts the
    RX at the pause and disconnects before any final reply.
    """
    device, phy = endpoints
    recheck_us = 60

    async def reevaluate(now_us, abort_us):
        raise asyncio.CancelledError

    os.write(phy.write_fd, ABORT_REEVAL_MESSAGE)
    with pytest.raises(asyncio.CancelledError):
        async with device.request(
            timeout=1, recheck_us=recheck_us, reevaluate=reevaluate
        ):
            await device.receive_frame(
                start_us=11,
                until_us=200,
                deadline_us=170,
                address=0x8E89BED6,
                modulation=Modulation.LE_1M,
                frequency_mhz=2402,
                sync_us=40,
                header_us=16,
                bitrate=1_000_000,
                packet_size=(2, 5),
                on_address=lambda _: None,
            )
    sent = os.read(phy.read_fd, 1024)
    assert sent.endswith(_abort_response(60, WIRE_NEVER) + HEADER.pack(DISCONNECT))
    # The device has closed its end after the disconnect.
    assert os.read(phy.read_fd, 1) == b''


async def test_reevaluation_rejects_a_recheck_that_does_not_advance(endpoints):
    """An answer whose recheck is not after the pause fails after an abort.

    The PHY still waits for an answer, so the device aborts the TX at the
    pause and disconnects without waiting for TX_END.
    """
    device, phy = endpoints
    recheck_us = 60
    reevaluate, _ = _reevaluations((170, 60))
    os.write(phy.write_fd, ABORT_REEVAL_MESSAGE)
    with pytest.raises(ValueError, match='must follow 60'):
        async with device.request(
            timeout=1, recheck_us=recheck_us, reevaluate=reevaluate
        ):
            await device.transmit_frame(
                b'ab',
                start_us=11,
                end_us=99,
                address=0x8E89BED6,
                modulation=Modulation.LE_1M,
                frequency_mhz=2402,
                power_dbm=0,
            )
    sent = os.read(phy.read_fd, 1024)
    assert sent.endswith(_abort_response(60, WIRE_NEVER) + HEADER.pack(DISCONNECT))
    assert device.write_fd is None


@pytest.mark.parametrize('header', [DISCONNECT, 0x1234])
async def test_unexpected_response_raises_python_exception(endpoints, header):
    """Verify ``device.wait`` raises when the PHY answers with a DISCONNECT or an
    unknown header instead of WAIT_END.
    """
    device, phy = endpoints

    async def respond():
        await phy.receive(12)
        await phy.send(HEADER.pack(header))

    with pytest.raises(RuntimeError):
        await asyncio.gather(device.wait(100), respond())
    assert device.read_fd is None and device.write_fd is None


@pytest.mark.skipif(sys.platform != 'linux', reason='PHY registration requires Linux')
def test_close_sends_disconnect_once_and_releases_registration(tmp_path):
    """Closing a connected device releases both FIFOs and its registration lock."""
    device = PhyConnection(tmp_path, 0)
    requests = Path(f'{device.prefix}.dtp')
    responses = Path(f'{device.prefix}.ptd')
    lock = Path(f'{device.prefix}.lock')
    os.mkfifo(requests)
    os.mkfifo(responses)

    with ExitStack() as resources:
        reader = os.open(requests, os.O_RDONLY | os.O_NONBLOCK)
        resources.callback(os.close, reader)
        resources.callback(device.close)
        device.connect(timeout=0)
        writer = os.open(responses, os.O_WRONLY | os.O_NONBLOCK)
        resources.callback(os.close, writer)
        assert lock.is_file()

        device.close()
        device.close()
        assert os.read(reader, 8) == pack('=I', 0xFFFF)
        assert os.read(reader, 1) == b''
        with pytest.raises(BrokenPipeError):
            os.write(writer, b'x')
        assert device.read_fd is None and device.write_fd is None
        assert not lock.exists()


@pytest.mark.skipif(sys.platform != 'linux', reason='PHY registration requires Linux')
def test_connect_timeout_removes_owned_registration(tmp_path):
    """A connect timeout removes only the registration this device created."""
    connection = PhyConnection(tmp_path, 0)
    with pytest.raises(TimeoutError, match='did not connect'):
        connection.connect(timeout=0)
    assert not Path(f'{connection.prefix}.lock').exists()
    assert connection.read_fd is None and connection.write_fd is None


def test_duplicate_registration_does_not_remove_other_device_lock(tmp_path):
    """A duplicate registration fails without removing the other device's lock."""
    lock = tmp_path / '2G4.d0.lock'
    lock.write_text('existing device')
    connection = PhyConnection(tmp_path, 0)
    with pytest.raises(FileExistsError):
        connection.connect()
    assert lock.read_text() == 'existing device'


def test_wait_sync_rejects_invalid_target_without_closing_connection(endpoints):
    device, phy = endpoints
    for invalid in (True, 1.0):
        with pytest.raises(TypeError, match='integer'):
            device.wait_sync(invalid)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match='unsigned 64-bit'):
        device.wait_sync(-1)
    assert device.read_fd is not None and device.write_fd is not None

    os.write(phy.write_fd, HEADER.pack(WAIT_END))
    device.wait_sync(42)
    assert os.read(phy.read_fd, HEADER.size + TIME.size) == (
        HEADER.pack(WAIT) + TIME.pack(42)
    )


async def _receive(device, version):
    common = dict(
        start_us=11,
        until_us=200,
        deadline_us=170,
        address=0x8E89BED6,
        frequency_mhz=2402,
        sync_us=40,
        header_us=16,
    )
    if version == 1:
        return await device.receive_frame(
            **common,
            modulation=Modulation.LE_1M,
            bitrate=1_000_000,
            packet_size=(2, 5),
            on_address=lambda _: None,
        )
    return await device.receive_frame_v2(
        **common,
        modulation=Modulation.LE_CODED,
        bitrate=125_000,
        coding=8,
        prelocked=False,
        max_packet_size=5,
    )


async def _assert_frames_rejected(device, reason):
    with pytest.raises(RuntimeError, match=reason):
        await device.transmit_frame(
            b'ab',
            start_us=10,
            end_us=20,
            address=0x8E89BED6,
            modulation=Modulation.LE_1M,
            frequency_mhz=2402,
            power_dbm=0,
        )
    for version in (1, 2):
        with pytest.raises(RuntimeError, match=reason):
            await _receive(device, version)


async def test_frame_operations_require_active_request(endpoints):
    device, _ = endpoints
    await _assert_frames_rejected(device, 'active request')
    assert device.read_fd is not None and device.write_fd is not None


@pytest.mark.parametrize('version', [1, 2])
async def test_receive_frame_preserves_unknown_status_code(endpoints, version):
    device, phy = endpoints
    if version == 1:
        os.write(phy.write_fd, pack('=IHHQQi', 0x103, 99, 0, 0, 80, 0))
    else:
        os.write(phy.write_fd, pack('=IQQQHiHH', 0x113, 0, 80, 0, 0, 0, 99, 0))
    async with asyncio.timeout(1), device.request():
        result = await _receive(device, version)
    assert result.status == 99
    assert type(result.status) is int
    assert not result.has_frame
    assert not result.crc_ok


async def test_frame_operations_reject_other_task_while_wait_is_in_flight(endpoints):
    device, phy = endpoints
    async with asyncio.timeout(1):
        waiter = asyncio.create_task(device.wait(100))
        await assert_request(phy, HEADER.pack(WAIT) + TIME.pack(100))

        # A different task must not inject frame ops or steal the WAIT_END reply.
        with pytest.raises(RuntimeError, match='task that entered request'):
            await device.send(HEADER.pack(WAIT) + TIME.pack(200))
        with pytest.raises(RuntimeError, match='task that entered request'):
            await device.receive(HEADER.size)
        with pytest.raises(RuntimeError, match='task that entered request'):
            await device.response(WAIT_END)
        await _assert_frames_rejected(device, 'task that entered request')

        # Peer saw nothing beyond the original WAIT; complete WAIT and reuse link.
        await phy.send(HEADER.pack(WAIT_END))
        await waiter
        assert device.read_fd is not None and device.write_fd is not None

        follow_up = asyncio.create_task(device.wait(200))
        await assert_request(phy, HEADER.pack(WAIT) + TIME.pack(200))
        await phy.send(HEADER.pack(WAIT_END))
        await follow_up
