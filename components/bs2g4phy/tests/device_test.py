# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BabbleSim FIFO registration, radio exchanges, and clock advancement."""

import asyncio
import fcntl
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from struct import pack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bs2g4phy import BabbleSimClock, Modulation, PhyConnection, RxStatus
from bs2g4phy.protocol import (
    DISCONNECT,
    HEADER,
    NEVER,
    TIME,
    WAIT,
    WAIT_END,
)

WIRE_NEVER = 0xFFFFFFFFFFFFFFFF


@pytest.fixture
def endpoints(tmp_path):
    if not hasattr(os, 'pipe2'):
        pytest.skip('FIFO tests require os.pipe2')
    read_request, write_request = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    read_response, write_response = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    device = PhyConnection(tmp_path, 0)
    device.read_fd, device.write_fd = read_response, write_request
    device._resources.callback(os.close, read_response)
    device._resources.callback(os.close, write_request)
    phy = PhyConnection(tmp_path, 0)
    phy.read_fd, phy.write_fd = read_request, write_response
    phy._resources.callback(os.close, read_request)
    phy._resources.callback(os.close, write_response)
    try:
        yield device, phy
    finally:
        device.close()
        phy.close()


async def assert_request(phy, expected):
    assert await phy.receive(len(expected)) == expected
    with pytest.raises(BlockingIOError):
        os.read(phy.read_fd, 1)


def test_failed_blocking_wait_cannot_reuse_a_late_ack(endpoints):
    """A timed-out blocking wait disconnects and cannot reuse a late ack.

    Purpose: Verify that when ``wait_sync`` times out, the device tears down its
    FIFOs, sends a DISCONNECT, and rejects a further wait as not connected, so a
    late PHY ack is never consumed by a stale request.

    Steps:
        1. Call ``wait_sync(1000, 0)`` and expect a timeout.
        2. Inspect the device file descriptors and busy flag.
        3. Call ``wait_sync(0, 5)`` again and read what the PHY received.

    Expected:
        - The first wait raises TimeoutError; the fds are None and not busy; the
          second wait raises RuntimeError 'not connected'; the PHY received the
          WAIT request followed by a DISCONNECT.
    """
    device, phy = endpoints
    with pytest.raises(TimeoutError, match='waiting for BabbleSim PHY'):
        device.wait_sync(1000, 0)
    assert device.read_fd is None and device.write_fd is None and not device._busy
    with pytest.raises(RuntimeError, match='not connected'):
        device.wait_sync(0, 5)
    assert os.read(phy.read_fd, 64) == (
        HEADER.pack(WAIT) + TIME.pack(1000) + HEADER.pack(DISCONNECT)
    )


@pytest.mark.asyncio
async def test_wait_packet_and_fragmented_ack(endpoints):
    """An async wait sends one WAIT and accepts a byte-fragmented ack.

    Purpose: Verify ``device.wait`` sends a single WAIT for the target and
    completes when the WAIT_END ack arrives one byte at a time.

    Steps:
        1. On the PHY side, receive the WAIT for 1234, then send WAIT_END byte
           by byte.
        2. Await ``device.wait(1234)`` concurrently.

    Expected:
        - The wait completes once the fragmented ack is fully received.
    """
    device, phy = endpoints

    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(device.wait(1234))
        await assert_request(phy, pack('=IQ', 0x01, 1234))
        for byte in pack('=I', 0x81):
            await phy.send(bytes([byte]))
            await asyncio.sleep(0)
    assert pending.result() == 1234


@pytest.mark.asyncio
async def test_blocking_clock_handles_fragmented_ack(endpoints):
    """The blocking clock wait also reassembles a fragmented ack.

    Purpose: Verify ``device.wait_sync`` (run in a thread) completes when
    WAIT_END arrives one byte at a time.

    Steps:
        1. On the PHY side, receive the WAIT for 1234 and send WAIT_END
           fragmented.
        2. Run ``wait_sync(1234, 5)`` in a thread concurrently.

    Expected:
        - The blocking wait completes once the fragmented ack is received.
    """
    device, phy = endpoints

    async def respond():
        await assert_request(phy, pack('=IQ', 0x01, 1234))
        for byte in pack('=I', 0x81):
            await phy.send(bytes([byte]))
            await asyncio.sleep(0)

    await asyncio.gather(asyncio.to_thread(device.wait_sync, 1234, 5), respond())


def test_blocking_clock_has_wall_watchdog_and_releases_request_state(endpoints):
    """The blocking clock wait times out on wall time and clears busy state.

    Purpose: Verify ``wait_sync`` enforces a wall-clock watchdog, raising
    TimeoutError when no ack arrives in time and leaving the device not busy.

    Steps:
        1. Call ``wait_sync(1234, 0.01)`` with no responder.

    Expected:
        - It raises TimeoutError mentioning 'waiting for BabbleSim' and
          ``device._busy`` is cleared.
    """
    device, _ = endpoints
    with pytest.raises(TimeoutError, match='waiting for BabbleSim'):
        device.wait_sync(1234, 0.01)
    assert not device._busy


@pytest.mark.parametrize('header', [DISCONNECT, 0x1234])
def test_blocking_clock_rejects_disconnect_or_invalid_ack(endpoints, header):
    """The blocking clock wait rejects a DISCONNECT or unknown ack.

    Purpose: Verify ``wait_sync`` raises when the PHY responds with a DISCONNECT
    or an unrecognized header instead of WAIT_END.

    Steps:
        1. Write the parametrized header (DISCONNECT or 0x1234) to the response
           FIFO.
        2. Call ``wait_sync(1234, 5)``.

    Expected:
        - ``RuntimeError`` is raised for both headers.
    """
    device, phy = endpoints
    os.write(phy.write_fd, HEADER.pack(header))
    with pytest.raises(RuntimeError):
        device.wait_sync(1234, 5)


@pytest.mark.skipif(not hasattr(os, 'pipe2'), reason='FIFO tests require os.pipe2')
def test_blocking_clock_detects_eof(tmp_path):
    """The blocking clock wait detects PHY EOF as a disconnection.

    Purpose: Verify ``wait_sync`` raises a disconnection error when the PHY
    response pipe reaches EOF (its write end is closed).

    Steps:
        1. Build a PhyConnection over nonblocking pipes and close the response
           write end to force EOF.
        2. Call ``wait_sync(1234, 5)``.

    Expected:
        - ``RuntimeError`` mentioning 'disconnected' is raised.
    """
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


@pytest.mark.asyncio
async def test_pending_request_does_not_block_loop_and_rejects_overlap(endpoints):
    """A pending wait leaves the loop free but rejects a second request.

    Purpose: Verify that a wait pending on the PHY does not block the event loop
    and that a second concurrent wait is rejected while the first is pending.

    Steps:
        1. Start ``device.wait(100)`` as a task and read its WAIT on the PHY.
        2. Attempt a second ``device.wait(200)``.
        3. Send WAIT_END and await the first wait.

    Expected:
        - The first task is not done before the ack; the second wait raises
          RuntimeError 'one pending request'; the first completes after the ack.
    """
    device, phy = endpoints
    pending = asyncio.create_task(device.wait(100))
    assert await phy.receive(12) == HEADER.pack(WAIT) + TIME.pack(100)
    assert not pending.done()
    with pytest.raises(RuntimeError, match='one pending request'):
        await device.wait(200)
    await phy.send(HEADER.pack(WAIT_END))
    await pending


@pytest.mark.asyncio
async def test_request_yields_deadline_and_releases_turn_on_cancellation(endpoints):
    device, _ = endpoints
    admit = AsyncMock(return_value=200)
    device.request_gate = SimpleNamespace(before_phy_request=admit)
    entered = asyncio.Event()

    async def request():
        async with device.request(100) as limit:
            assert limit == 200
            entered.set()
            await asyncio.Future()

    pending = asyncio.create_task(request())
    await asyncio.wait_for(entered.wait(), timeout=1)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    admit.assert_awaited_once_with(100)

    async with device.request(150) as limit:
        assert limit == 200
    admit.assert_awaited_with(150)


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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
        async with device.request(123):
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


@pytest.mark.asyncio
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
        async with device.request(11):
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
        assert (result.packet, result.status, result.last_us) == (
            b'',
            RxStatus.IN_PROGRESS,
            47,
        )
        async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
            follow_up = tasks.create_task(device.wait(100))
            await assert_request(phy, pack('=IQ', 0x01, 100))
            await phy.send(pack('=I', 0x81))
        assert follow_up.result() == 100
    else:
        assert (result.packet, result.status, result.last_us) == (
            payload,
            RxStatus.OK,
            99,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize('header', [DISCONNECT, 0x1234])
async def test_unexpected_response_raises_python_exception(endpoints, header):
    """An unexpected async wait response raises a Python exception.

    Purpose: Verify ``device.wait`` raises when the PHY answers with a
    DISCONNECT or an unknown header instead of WAIT_END.

    Steps:
        1. On the PHY side, consume the WAIT and send the parametrized header.
        2. Await ``device.wait(100)`` concurrently.

    Expected:
        - ``RuntimeError`` is raised and the connection is closed for both headers.
    """
    device, phy = endpoints

    async def respond():
        await phy.receive(12)
        await phy.send(HEADER.pack(header))

    with pytest.raises(RuntimeError):
        await asyncio.gather(device.wait(100), respond())
    assert device.read_fd is None and device.write_fd is None


@pytest.mark.skipif(sys.platform != 'linux', reason='PHY registration requires Linux')
@pytest.mark.asyncio
async def test_close_sends_disconnect_once_and_releases_registration(tmp_path):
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
        await device.connect(timeout=0)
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
@pytest.mark.asyncio
async def test_connect_timeout_removes_owned_registration(tmp_path):
    """A connect timeout removes only the registration this device created.

    Purpose: Verify that when ``connect`` times out, the device removes its own
    PHY lock file and leaves its file descriptors unset.

    Steps:
        1. Build a PhyConnection and call ``connect(timeout=0)``.

    Expected:
        - ``TimeoutError`` 'did not connect' is raised; the ``.lock`` file does
          not exist; both file descriptors are ``None``.
    """
    connection = PhyConnection(tmp_path, 0)
    with pytest.raises(TimeoutError, match='did not connect'):
        await connection.connect(timeout=0)
    assert not Path(f'{connection.prefix}.lock').exists()
    assert connection.read_fd is None and connection.write_fd is None


@pytest.mark.asyncio
async def test_duplicate_registration_does_not_remove_other_device_lock(tmp_path):
    """A duplicate registration fails without removing the other device's lock.

    Purpose: Verify that connecting when a lock for the same device id already
    exists raises ``FileExistsError`` and leaves the existing lock untouched.

    Steps:
        1. Write an existing lock file for device 0.
        2. Build a PhyConnection and call ``connect``.

    Expected:
        - ``FileExistsError`` is raised and the existing lock content is
          unchanged.
    """
    lock = tmp_path / '2G4.d0.lock'
    lock.write_text('existing device')
    connection = PhyConnection(tmp_path, 0)
    with pytest.raises(FileExistsError):
        await connection.connect()
    assert lock.read_text() == 'existing device'


@pytest.mark.asyncio
async def test_host_clock_changes_only_after_its_own_ack(endpoints):
    """The clock advances only after the PHY acknowledges, and stays monotonic.

    Purpose: Verify ``BabbleSimClock.advance_to_us`` sends a WAIT for the target
    time, holds ``now_us`` until the PHY sends WAIT_END, then reports the target,
    and rejects any non-monotonic target afterwards.

    Steps:
        1. Create a clock on the device endpoint and advance it to 1234 us in a
           thread.
        2. From the PHY side, receive the WAIT request, assert the clock has not
           advanced, then send WAIT_END.
        3. After the ack, request targets 1233, NEVER and -1.

    Expected:
        - The advance returns 1234 and ``now_us`` becomes 1234 only after the
          ack.
        - Each decreasing or invalid target raises ``ValueError`` mentioning
          'nondecreasing'.
    """
    device, phy = endpoints
    clock = BabbleSimClock(device)

    async def respond():
        assert await phy.receive(12) == HEADER.pack(WAIT) + TIME.pack(1234)
        assert clock.now_us == 0
        await phy.send(HEADER.pack(WAIT_END))

    result, _ = await asyncio.gather(
        asyncio.to_thread(clock.advance_to_us, 1234), respond()
    )
    assert result == clock.now_us == 1234
    for invalid in (1233, NEVER, -1):
        with pytest.raises(ValueError, match='nondecreasing'):
            clock.advance_to_us(invalid)
