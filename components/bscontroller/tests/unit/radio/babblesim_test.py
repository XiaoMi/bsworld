# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""FIFO framing, PHY acknowledgements and endpoint/session cleanup."""

import asyncio
import os
import select
from concurrent.futures import ThreadPoolExecutor
from struct import Struct
from threading import Event

import pytest
from bs2g4phy import (
    NEVER,
    Modulation,
    RxStatus,
    frequency_offset,
)

from bscontroller.linklayer import PDU_ADV_ACCESS_ADDRESS, PDU_HEADER_SIZE
from bscontroller.radio.babblesim import BabbleSimRadio
from bscontroller.radio.base import (
    PHY_1M_ADDRESS_TIME_US,
    PHY_1M_BITRATE_BPS,
    PHY_1M_OCTET_TIME_US,
    PHY_ADV_CHANNEL_FREQUENCIES_MHZ,
    RADIO_SWITCH_TIME_US,
    AirPacket,
    Phy,
    channel_frequency_mhz,
)
from bscontroller.radio.packet import crc24
from bscontroller.runtime.event_loop import ControllerEventLoop

# Native message layouts used by the test peer on the other end of the pipe.
HEADER = Struct('=I')
TIME = Struct('=Q')
TX = Struct('=QQQQIHhhH')
RX = Struct('=QIIHhhHHHHIQQ')
RX_DONE = Struct('=HHQQi')
TX_V2 = Struct('=QQQQQQQHhhHH')
RX_V2 = Struct('=QQQIIIHhhHHHHHHBBB')
RX_V2_DONE = Struct('=QQQHiHH')
WAIT, WAIT_END, DISCONNECT = 0x01, 0x81, 0xFFFF
TX_REQUEST, TX_V2_REQUEST, TX_END = 0x02, 0x22, 0x100
RX_REQUEST, RX_CONTINUE, RX_ADDRESS, RX_END = 0x11, 0x12, 0x102, 0x103
RX_V2_REQUEST, RX_V2_CONTINUE, RX_V2_ADDRESS, RX_V2_END = 0x31, 0x16, 0x112, 0x113


@pytest.mark.parametrize('buffered', [False, True])
def test_controller_drains_callbacks_before_wait_and_blocks_until_ack(
    blocking_endpoints, buffered
):
    """A clock wait drains ready callbacks first, then blocks until the PHY ack.

    Purpose: Verify ``BabbleSimRadio.advance_toward_us`` flushes all queued
    callbacks before sending the WAIT request, does not run a callback submitted
    during the wait until the PHY acknowledges, and resumes that callback after
    ``run_due_now``, whether or not the ack was already buffered.

    Steps:
        1. Run the radio's controller loop; optionally pre-buffer WAIT_END.
        2. Queue a chain of 8 nested callbacks and, mid-wait, a 'send' callback.
        3. On the PHY side, read the WAIT, assert the nested callbacks ran and
           (when not buffered) that the mid-wait callback did not, then send
           WAIT_END; await ``advance_toward_us`` and ``run_due_now``.

    Expected:
        - The WAIT target is 1000; the nested callbacks ran in order before the
          wait; the final event order is the countdown then 'ack' then 'io'.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    events = []
    if buffered:
        os.write(phy.write_fd, HEADER.pack(WAIT_END))

    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)
        send = device.send

        async def submit(packet):
            loop.call_soon(events.append, 'io')
            await send(packet)

        device.send = submit

        def respond():
            assert select.select([phy.read_fd], [], [], 5)[0]
            assert os.read(phy.read_fd, 12) == HEADER.pack(WAIT) + TIME.pack(1000)
            assert events[:9] == list(range(8, -1, -1))
            if not buffered:
                # A callback submitted during the wait cannot execute before ACK.
                assert 'io' not in events
                for byte in HEADER.pack(WAIT_END):
                    os.write(phy.write_fd, bytes([byte]))

        def nested(depth):
            events.append(depth)
            if depth:
                loop.call_soon(nested, depth - 1)

        async def exercise():
            loop.call_soon(nested, 8)
            assert await radio.advance_toward_us(1000) == 1000
            events.append('ack')
            await loop.run_due_now()
            assert events == [*range(8, -1, -1), 'ack', 'io']

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)


def test_stop_abandons_the_first_grant_and_disconnects(blocking_endpoints):
    """Setting ``stop`` ends a blocking first grant that the PHY never answers.

    Purpose: Verify that ``synchronize(stop=...)`` watches the event while it
    waits, raises ``InterruptedError`` once it is set, and closes the
    connection, so that a late reply cannot be taken for a later request.

    Expected:
        - The PHY received the WAIT, then DISCONNECT; the radio is closed.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    stop = Event()

    def respond():
        assert select.select([phy.read_fd], [], [], 5)[0]
        assert os.read(phy.read_fd, 12) == HEADER.pack(WAIT) + TIME.pack(0)
        stop.set()

    with ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(respond)
        with pytest.raises(InterruptedError):
            radio.synchronize(stop=stop)
        response.result(timeout=5)
    assert device.read_fd is None
    assert os.read(phy.read_fd, 4) == HEADER.pack(DISCONNECT)


def test_controller_timer_shortens_wait_on_same_radio_endpoint(blocking_endpoints):
    """A controller timer shortens the WAIT target, then the full wait resumes.

    Purpose: Verify a pending timer bounds the next ``advance_toward_us`` so the PHY
    is asked to wait only to the timer's time; after the timer fires a second
    advance reaches the originally requested time.

    Steps:
        1. Run the radio's loop and schedule a 0.5 ms timer recording ``now_us``.
        2. Advance toward 5000 us twice, acking each WAIT on the PHY side and
           recording the targets.

    Expected:
        - The first advance returns 500 (the timer) and the timer fired then;
          the second returns 5000; the recorded WAIT targets are [500, 5000].
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    fired = []
    targets = []
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            for _ in range(2):
                assert select.select([phy.read_fd], [], [], 5)[0]
                request = os.read(phy.read_fd, 12)
                assert request[:4] == HEADER.pack(WAIT)
                targets.append(TIME.unpack(request[4:])[0])
                os.write(phy.write_fd, HEADER.pack(WAIT_END))

        async def exercise():
            loop.call_later(0.0005, lambda: fired.append(radio.now_us))
            assert await radio.advance_toward_us(5000) == 500
            assert await radio.advance_toward_us(5000) == 5000
            assert fired == [500]
            assert targets == [500, 5000]

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)


def test_controller_timer_precedes_scheduled_tx_without_changing_rf_time(
    blocking_endpoints,
):
    """A timer fires before a future scheduled TX without shifting RF time.

    Purpose: Verify that when a transmit is scheduled in the future, a timer due
    earlier runs first (via intermediate WAITs) while the actual transmit still
    occurs at its scheduled RF time.

    Steps:
        1. Run the radio's loop and schedule a 2 ms timer recording ``now_us``.
        2. Transmit a PDU scheduled at 3000 us; on the PHY side service WAITs
           (target <= 2001) then the TX_REQUEST, asserting the timer fired and
           the packet/CRC are correct, and ack TX_END at 3079.

    Expected:
        - The transmit completes at 3080 with ``radio.now_us == 3079``; the
          timer fired at ~2000 before the TX request arrived.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    fired = []
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            while True:
                assert select.select([phy.read_fd], [], [], 5)[0]
                header = os.read(phy.read_fd, HEADER.size)
                if header == HEADER.pack(WAIT):
                    target = TIME.unpack(os.read(phy.read_fd, TIME.size))[0]
                    assert target <= 2001
                    os.write(phy.write_fd, HEADER.pack(WAIT_END))
                else:
                    assert header == HEADER.pack(TX_REQUEST)
                    request = TX.unpack(os.read(phy.read_fd, TX.size))
                    assert request[:PDU_HEADER_SIZE] == (3000, 3079)
                    assert fired == [pytest.approx(2000, abs=1)]
                    assert os.read(phy.read_fd, 5) == b'\x02\x00' + crc24(b'\x02\x00')
                    os.write(phy.write_fd, HEADER.pack(TX_END) + TIME.pack(3079))
                    return

        async def exercise():
            loop.call_later(0.002, lambda: fired.append(radio.now_us))
            assert await radio.transmit(37, b'\x02\x00', start_us=3000) == 3080
            assert radio.now_us == 3079

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)


ABORT_REEVAL, ABORT_REEVAL_RESPONSE = 0x101, 0x15
ABORT = Struct('=QQ')


def _read_exactly(fd, size):
    data = b''
    while len(data) < size:
        assert select.select([fd], [], [], 5)[0]
        data += os.read(fd, size - len(data))
    return data


@pytest.mark.parametrize('new_deadline', [None, 100])
def test_controller_timer_updates_reception_deadline(blocking_endpoints, new_deadline):
    """RX at a Host timer continues with the updated deadline."""
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    fired = []
    abort = NEVER if new_deadline is None else new_deadline
    end = 1000 if new_deadline is None else new_deadline
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            assert _read_exactly(phy.read_fd, HEADER.size) == HEADER.pack(RX_REQUEST)
            request = RX.unpack(_read_exactly(phy.read_fd, RX.size))
            assert request[:2] == (1, 999)
            assert request[-2:] == (NEVER, 50)
            assert fired == []
            os.write(phy.write_fd, HEADER.pack(ABORT_REEVAL))
            answer = _read_exactly(phy.read_fd, HEADER.size + ABORT.size)
            assert answer == HEADER.pack(ABORT_REEVAL_RESPONSE) + ABORT.pack(
                abort, NEVER
            )
            assert fired == [(50, 50)]
            os.write(
                phy.write_fd, HEADER.pack(RX_END) + RX_DONE.pack(4, 0, end, end, 0)
            )

        async def exercise():
            loop.call_later(0.00005, lambda: fired.append((loop.now_us, radio.now_us)))
            assert (
                await radio.receive(
                    37, 1000, interrupt_at_us=lambda: new_deadline if fired else None
                )
                is None
            )
            assert radio.now_us == end

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)


def test_reception_ends_at_a_pause_once_no_role_wants_it(blocking_endpoints):
    """Work at a pause that ends every use of a reception stops it there.

    Purpose: Verify that a reception given ``wanted`` answers the PHY's pause
    with an abort at that time once ``wanted()`` is false, as after a Host
    command that stops scanning, and returns no frame from then on.

    Expected:
        - The answer aborts at 50 with no further recheck; the radio's time is
          the pause and ``receive`` returns None.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    scanning = True
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            assert _read_exactly(phy.read_fd, HEADER.size) == HEADER.pack(RX_REQUEST)
            assert RX.unpack(_read_exactly(phy.read_fd, RX.size))[-1] == 50
            os.write(phy.write_fd, HEADER.pack(ABORT_REEVAL))
            answer = _read_exactly(phy.read_fd, HEADER.size + ABORT.size)
            assert answer == HEADER.pack(ABORT_REEVAL_RESPONSE) + ABORT.pack(50, NEVER)
            os.write(phy.write_fd, HEADER.pack(RX_END) + RX_DONE.pack(4, 0, 50, 50, 0))

        def stop_scanning():
            nonlocal scanning
            scanning = False

        async def exercise():
            loop.call_later(0.00005, stop_scanning)
            assert await radio.receive(37, 1000, wanted=lambda: scanning) is None
            assert radio.now_us == 50

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)


def test_transmission_ends_at_a_pause_once_no_role_wants_it(blocking_endpoints):
    """Work at a pause inside a transmission that ends every use of it cuts it.

    Purpose: Verify that a transmission given ``wanted`` answers the PHY's pause
    with an abort at that time once ``wanted()`` is false, as after a Host
    command that cancels the initiation sending CONNECT_IND, and that the cut
    frame is neither captured nor reported as sent.

    Expected:
        - The answer aborts at 50 with no further recheck; ``transmit``
          returns None at 50 and the capture stays empty.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    captured = []
    radio.on_air_packet = captured.append
    initiating = True
    pdu = bytes(40)
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            assert _read_exactly(phy.read_fd, HEADER.size) == HEADER.pack(TX_REQUEST)
            request = TX.unpack(_read_exactly(phy.read_fd, TX.size))
            assert request[3] == 50
            _read_exactly(phy.read_fd, request[-1])
            os.write(phy.write_fd, HEADER.pack(ABORT_REEVAL))
            answer = _read_exactly(phy.read_fd, HEADER.size + ABORT.size)
            assert answer == HEADER.pack(ABORT_REEVAL_RESPONSE) + ABORT.pack(50, NEVER)
            os.write(phy.write_fd, HEADER.pack(TX_END) + TIME.pack(50))

        def cancel():
            nonlocal initiating
            initiating = False

        async def exercise():
            loop.call_later(0.00005, cancel)
            assert await radio.transmit(37, pdu, wanted=lambda: initiating) is None
            assert radio.now_us == 50

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)
    assert not captured


def test_transmission_is_skipped_once_work_before_it_ends_every_use(blocking_endpoints):
    """Work due before a transmission that ends every use of it skips the TX.

    Purpose: Verify that a transmission given ``wanted`` requests no TX once
    ``wanted()`` is false after the work due before its start, as after a Host
    command that disables advertising just before AUX_ADV_IND.

    Expected:
        - The PHY sees only the WAIT up to the work, and no TX request;
          ``transmit`` returns None at the work's time, captures nothing and
          leaves the radio's switching state as it was.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    captured = []
    radio.on_air_packet = captured.append
    advertising = True
    ready_us = radio.earliest_start_us(37, Phy.LE_1M, transmit=True)
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            assert _read_exactly(phy.read_fd, HEADER.size) == HEADER.pack(WAIT)
            assert TIME.unpack(_read_exactly(phy.read_fd, TIME.size)) == (50,)
            os.write(phy.write_fd, HEADER.pack(WAIT_END))
            if select.select([phy.read_fd], [], [], 0.5)[0]:
                header = _read_exactly(phy.read_fd, HEADER.size)
                request = TX.unpack(_read_exactly(phy.read_fd, TX.size))
                _read_exactly(phy.read_fd, request[-1])
                os.write(phy.write_fd, HEADER.pack(TX_END) + TIME.pack(request[1]))
                raise AssertionError(('unexpected request', header))

        def disable():
            nonlocal advertising
            advertising = False

        async def exercise():
            loop.call_later(0.00005, disable)
            sent = await radio.transmit(
                37, bytes(2), start_us=100, wanted=lambda: advertising
            )
            assert sent is None
            assert radio.now_us == 50

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)
    assert not captured
    assert radio.earliest_start_us(37, Phy.LE_1M, transmit=True) == max(ready_us, 51)


def test_transmission_is_skipped_at_the_first_work_that_ends_every_use(
    blocking_endpoints,
):
    """The radio checks a pending TX right after each timer before its start.

    Purpose: Verify that once work at one timer ends every use of the frame,
    ``transmit`` returns at that timer's time, before a later timer that is
    still due before the start, so the Link Layer plans anew at once.

    Expected:
        - The PHY sees only the WAIT up to the first timer; ``transmit``
          returns None at 50 us, and the 70 us timer has not run.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    advertising = True
    later = []
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            assert _read_exactly(phy.read_fd, HEADER.size) == HEADER.pack(WAIT)
            assert TIME.unpack(_read_exactly(phy.read_fd, TIME.size)) == (50,)
            os.write(phy.write_fd, HEADER.pack(WAIT_END))
            assert not select.select([phy.read_fd], [], [], 0.5)[0]

        def disable():
            nonlocal advertising
            advertising = False

        async def exercise():
            loop.call_later(0.00005, disable)
            timer = loop.call_later(0.00007, later.append, 'ran')
            sent = await radio.transmit(
                37, bytes(2), start_us=100, wanted=lambda: advertising
            )
            timer.cancel()
            assert sent is None
            assert radio.now_us == 50

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)
    assert later == []


def test_reception_is_skipped_once_work_before_it_ends_every_use(blocking_endpoints):
    """Work due before a reception that ends every use of it skips the RX.

    Purpose: Verify that a reception given ``wanted`` requests no RX once
    ``wanted()`` is false after the work due before its start, as after a
    Host command that stops scanning between two scan windows.

    Expected:
        - The PHY sees only the WAIT up to the work, and no RX request;
          ``receive`` returns None at the work's time.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    scanning = True
    with asyncio.Runner(
        loop_factory=lambda: ControllerEventLoop(radio.clock)
    ) as runner:
        loop = runner.get_loop()
        radio.attach_loop(loop)

        def respond():
            assert _read_exactly(phy.read_fd, HEADER.size) == HEADER.pack(WAIT)
            assert TIME.unpack(_read_exactly(phy.read_fd, TIME.size)) == (50,)
            os.write(phy.write_fd, HEADER.pack(WAIT_END))
            if select.select([phy.read_fd], [], [], 0.5)[0]:
                # End the RX it should not have requested, then fail.
                header = _read_exactly(phy.read_fd, HEADER.size)
                _read_exactly(phy.read_fd, RX.size)
                os.write(
                    phy.write_fd, HEADER.pack(RX_END) + RX_DONE.pack(4, 0, 100, 100, 0)
                )
                raise AssertionError(('unexpected request', header))

        def stop_scanning():
            nonlocal scanning
            scanning = False

        async def exercise():
            loop.call_later(0.00005, stop_scanning)
            received = await radio.receive(
                37, 1000, start_us=100, wanted=lambda: scanning
            )
            assert received is None
            assert radio.now_us == 50

        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(respond)
            runner.run(exercise())
            response.result(timeout=5)


@pytest.mark.parametrize('now_us', [0, 1234])
def test_synchronize_waits_for_ack_without_advancing_time(blocking_endpoints, now_us):
    """synchronize sends a WAIT for the current time and does not advance it.

    Purpose: Verify ``BabbleSimRadio.synchronize`` blocks at the current
    simulation time: it sends WAIT for ``now_us`` and leaves ``now_us``
    unchanged after the ack, for both zero and non-zero start times.

    Steps:
        1. Set the radio's ``now_us`` to the parametrized value.
        2. On a PHY thread, receive the WAIT for ``now_us``, assert the time is
           unchanged, then send WAIT_END fragmented.
        3. Call ``synchronize``, which blocks until the ack.

    Expected:
        - The WAIT target equals ``now_us`` and ``radio.now_us`` is unchanged
          afterward.
    """
    device, phy = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    radio.now_us = now_us

    def respond():
        assert select.select([phy.read_fd], [], [], 5)[0]
        assert os.read(phy.read_fd, 12) == HEADER.pack(WAIT) + TIME.pack(now_us)
        assert radio.now_us == now_us
        for byte in HEADER.pack(WAIT_END):
            os.write(phy.write_fd, bytes([byte]))

    with ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(respond)
        radio.synchronize()
        response.result(timeout=5)
    assert radio.now_us == now_us


@pytest.mark.asyncio
async def test_tx_packet_layout_crc_and_completion_time(endpoints):
    """A transmit sends the exact TX request layout, CRC and completion time.

    Purpose: Verify ``BabbleSimRadio.transmit`` builds the TX request with the
    correct timing, Access Address, modulation, frequency and length, appends
    the computed CRC, and captures the frame once TX_END confirms transmission.

    Steps:
        1. Transmit a 2-octet PDU on channel 37.
        2. On the PHY side, receive the TX_REQUEST header and fields, assert
           each field, receive the packet (PDU + CRC) and send TX_END at 80.

    Expected:
        - The TX fields match the expected tuple; the received bytes equal
          PDU+CRC; ``radio.now_us`` is 80 and the returned end time is 81.
        - The capture has the on-air bytes and the start time of 1 µs.
    """
    device, phy = endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    capture = []
    radio.on_air_packet = capture.append
    pdu = b'\x02\x00'
    packet = pdu + crc24(pdu)

    async def respond():
        assert await phy.receive(HEADER.size) == HEADER.pack(TX_REQUEST)
        request = TX.unpack(await phy.receive(TX.size))
        assert request == (
            1,
            80,
            NEVER,
            NEVER,
            PDU_ADV_ACCESS_ADDRESS,
            Modulation.LE_1M,
            frequency_offset(PHY_ADV_CHANNEL_FREQUENCIES_MHZ[37]),
            0,
            len(packet),
        )
        assert await phy.receive(len(packet)) == packet
        assert not capture
        await phy.send(HEADER.pack(TX_END) + TIME.pack(80))

    end, _ = await asyncio.gather(radio.transmit(37, pdu), respond())
    assert radio.now_us == 80 and end == 81
    assert len(capture) == 1
    assert capture[0].start_us == 1
    assert capture[0].channel == 37
    assert capture[0].access_address == PDU_ADV_ACCESS_ADDRESS
    assert capture[0].phy == Phy.LE_1M
    assert capture[0].packet == packet and capture[0].crc_valid


@pytest.mark.asyncio
async def test_coded_tx_sends_crc_after_the_coding_indicator_and_captures_it(
    endpoints,
):
    """A Coded PHY transmission computes the CRC once, before segmentation.

    Steps:
        Send a PDU on LE Coded. Read the Coding Indicator and the payload of
        the PHY transmission.

    Expected:
        The Coding Indicator selects S=8. The FEC2 payload and the capture
        carry the PDU and its CRC.
    """
    endpoint, peer = endpoints
    radio = BabbleSimRadio()
    radio.connection = endpoint
    capture = []
    radio.on_air_packet = capture.append
    pdu = bytes((1, 1, 0))
    packet = pdu + crc24(pdu)

    async def acknowledge():
        for payload in (b'\x00', packet):
            assert await peer.receive(HEADER.size) == HEADER.pack(TX_V2_REQUEST)
            fields = TX_V2.unpack(await peer.receive(TX_V2.size))
            assert await peer.receive(fields[-1]) == payload
            await peer.send(HEADER.pack(TX_END) + TIME.pack(fields[1]))

    await asyncio.gather(radio.transmit(37, pdu, phy=Phy.LE_CODED), acknowledge())
    assert [record.packet for record in capture] == [packet]


@pytest.mark.asyncio
async def test_tx_switching_rejects_early_start_before_submitting_phy(endpoints):
    """A transmit starting before the radio is ready is rejected locally.

    Purpose: Verify ``transmit`` rejects a scheduled start earlier than the
    switch gap allows before any request reaches the PHY, and leaves the switch
    state unchanged.

    Steps:
        1. Complete a 1M transmit on channel 37 ending at 100 and set now to 99.
        2. Transmit on channel 38 with a start one microsecond before the
           earliest allowed.

    Expected:
        - ``ValueError`` 'before the radio is ready' is raised; nothing was
          written to the PHY; the switch state is still (37, LE_1M, True).
    """
    device, phy = endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    radio.now_us = 99
    radio.switch.complete(37, Phy.LE_1M, transmit=True, end_us=100)
    with pytest.raises(ValueError, match='before the radio is ready'):
        await radio.transmit(38, b'\x02\x00', start_us=100 + RADIO_SWITCH_TIME_US - 1)
    assert not select.select([phy.read_fd], [], [], 0)[0]
    assert radio.switch.state == (37, Phy.LE_1M, True)


@pytest.mark.asyncio
@pytest.mark.parametrize('start_us', [None, 100])
@pytest.mark.parametrize('switch_time_us', [0, RADIO_SWITCH_TIME_US])
async def test_rx_switching_prevents_reception_before_radio_is_ready(
    endpoints, start_us, switch_time_us
):
    """A receive window starts no earlier than the switch gap allows.

    Purpose: Verify ``receive`` pushes the RX window start to the earliest time
    the radio is ready after a prior transmit, for both zero and nonzero switch
    times and whether or not an explicit start is given.

    Steps:
        1. Complete a 1M transmit on channel 37 ending at 100 and set now to 99.
        2. Receive on channel 37 until 1000 with the parametrized start.
        3. On the PHY side, assert the RX request start equals ``100 +
           switch_time_us`` and end NO_SYNC.

    Expected:
        - The RX request begins at the ready time; receive returns ``None``.
    """
    device, phy = endpoints
    radio = BabbleSimRadio(switch_time_us=switch_time_us)
    radio.connection = device
    radio.now_us = 99
    radio.switch.complete(37, Phy.LE_1M, transmit=True, end_us=100)
    ready_us = 100 + switch_time_us

    async def respond():
        assert await phy.receive(HEADER.size) == HEADER.pack(RX_REQUEST)
        request = RX.unpack(await phy.receive(RX.size))
        assert request[:2] == (ready_us, 1000 - ready_us)
        await phy.send(
            HEADER.pack(RX_END) + RX_DONE.pack(RxStatus.NO_SYNC, 0, 1000, 1000, 0)
        )

    result, _ = await asyncio.gather(
        radio.receive(37, 1000, start_us=start_us), respond()
    )
    assert result is None


@pytest.mark.asyncio
async def test_zero_switch_time_submits_back_to_back_tx_on_different_channels(
    endpoints,
):
    """Zero switch time lets two transmits run back to back across channels.

    Purpose: Verify that with a zero switch time two consecutive transmits on
    different channels are scheduled contiguously, the second starting right
    where the first ended.

    Steps:
        1. Transmit the same PDU on channel 37 then channel 38.
        2. On the PHY side, assert each TX starts at 1 and at ``1 + duration``
           with the right packet, and ack each TX_END.

    Expected:
        - The final completion time is ``1 + 2 * duration``.
    """
    device, phy = endpoints
    radio = BabbleSimRadio(switch_time_us=0)
    radio.connection = device
    pdu = b'\x02\x00'
    duration = Phy.LE_1M.airtime_us(len(pdu))

    async def respond():
        for start in (1, 1 + duration):
            assert await phy.receive(HEADER.size) == HEADER.pack(TX_REQUEST)
            request = TX.unpack(await phy.receive(TX.size))
            assert request[:2] == (start, start + duration - 1)
            assert await phy.receive(request[-1]) == pdu + crc24(pdu)
            await phy.send(HEADER.pack(TX_END) + TIME.pack(request[1]))

    async def transmit():
        await radio.transmit(37, pdu)
        return await radio.transmit(38, pdu)

    end, _ = await asyncio.gather(transmit(), respond())
    assert end == 1 + 2 * duration


@pytest.mark.asyncio
async def test_rx_window_inside_switching_interval_submits_only_wait(endpoints):
    """A receive window wholly inside the switch gap submits only a WAIT.

    Purpose: Verify that if a requested RX window ends before the radio is ready
    to receive, ``receive`` submits a WAIT to the window end instead of an RX
    request and leaves the switch state unchanged.

    Steps:
        1. Complete a 1M transmit on channel 37 ending at 100 and set now to 99.
        2. Receive on channel 37 until ``100 + RADIO_SWITCH_TIME_US``.
        3. On the PHY side, assert a WAIT to that time is sent and ack it.

    Expected:
        - Receive returns ``None`` and the switch state is still
          (37, LE_1M, True).
    """
    device, phy = endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    radio.now_us = 99
    radio.switch.complete(37, Phy.LE_1M, transmit=True, end_us=100)
    until = 100 + RADIO_SWITCH_TIME_US

    async def respond():
        assert await phy.receive(HEADER.size) == HEADER.pack(WAIT)
        assert TIME.unpack(await phy.receive(TIME.size))[0] == until
        await phy.send(HEADER.pack(WAIT_END))

    result, _ = await asyncio.gather(radio.receive(37, until), respond())
    assert result is None
    assert radio.switch.state == (37, Phy.LE_1M, True)


@pytest.mark.asyncio
@pytest.mark.parametrize('search_until_us', [140, 1000])
@pytest.mark.parametrize(
    'status,accept_bad_crc,received',
    [
        (RxStatus.OK, False, True),
        (RxStatus.CRC_ERROR, False, False),
        (RxStatus.CRC_ERROR, True, True),
    ],
)
async def test_rx_address_handshake_and_crc(
    endpoints, status, accept_bad_crc, received, search_until_us
):
    """A reception runs the address handshake and honors the CRC accept policy.

    Purpose: Verify ``receive`` submits the full RX request, drives the
    RX_ADDRESS/RX_CONTINUE handshake, and returns the packet with its RSSI and
    timing only when the CRC is good or bad CRC is accepted, across search
    windows and status/accept combinations.

    Steps:
        1. Start ``receive`` with the parametrized ``search_until_us`` and
           ``accept_bad_crc``.
        2. On the PHY side, assert the RX request fields, send RX_ADDRESS, the
           in-progress acquisition and the packet fragments, then RX_END.

    Expected:
        - ``radio.now_us`` ends at 179; the result is present iff ``received``;
          when present its PDU, RSSI (-45), start (100) and end (180) match and
          ``valid_crc`` reflects whether the status was OK.
        - The capture retains all bytes and the CRC status even when the
          Controller rejects the reception.
    """
    device, phy = endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    capture = []
    radio.on_air_packet = capture.append
    pdu = b'\x02\x00'
    packet = pdu + crc24(pdu)
    done = RX_DONE.pack(status, len(packet), 139, 179, -45 << 16)
    acquired = RX_DONE.pack(RxStatus.IN_PROGRESS, len(packet), 139, 139, -45 << 16)

    async def respond():
        assert await phy.receive(HEADER.size) == HEADER.pack(RX_REQUEST)
        request = RX.unpack(await phy.receive(RX.size))
        assert request == (
            1,
            search_until_us - 1,
            PDU_ADV_ACCESS_ADDRESS,
            Modulation.LE_1M,
            frequency_offset(PHY_ADV_CHANNEL_FREQUENCIES_MHZ[37]),
            0,
            2,
            0,
            PHY_1M_ADDRESS_TIME_US,
            PDU_HEADER_SIZE * PHY_1M_OCTET_TIME_US,
            PHY_1M_BITRATE_BPS,
            NEVER,
            NEVER,
        )
        for chunk in (
            HEADER.pack(RX_ADDRESS),
            acquired[:7],
            acquired[7:],
            packet[:1],
            packet[1:],
        ):
            await phy.send(chunk)
            await asyncio.sleep(0)
        assert await phy.receive(HEADER.size) == HEADER.pack(RX_CONTINUE)
        assert radio.now_us == 139
        await phy.send(HEADER.pack(RX_END) + done)

    result, _ = await asyncio.gather(
        radio.receive(37, search_until_us, accept_bad_crc=accept_bad_crc), respond()
    )
    assert radio.now_us == 179
    assert capture == [
        AirPacket(
            100,
            37,
            PDU_ADV_ACCESS_ADDRESS,
            Phy.LE_1M,
            0,
            packet,
            rssi=-45,
            crc_valid=status == RxStatus.OK,
        )
    ]
    assert (result is not None) == received
    if result is not None:
        assert (result.pdu, result.rssi, result.start_us, result.end_us) == (
            pdu,
            -45,
            100,
            180,
        )
        assert result.valid_crc == (status == RxStatus.OK)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'status',
    [
        RxStatus.CRC_ERROR,
        RxStatus.HEADER_ERROR,
        RxStatus.NO_SYNC,
    ],
)
async def test_rx_failure_has_no_packet_payload(endpoints, status):
    """A failed reception returns no packet and advances to the window end.

    Purpose: Verify ``receive`` returns ``None`` for each failure status (CRC
    error, header error, no sync) and advances the clock to the window end.

    Steps:
        1. Start ``receive`` to 1000 us.
        2. On the PHY side, consume the RX request and send RX_END with the
           parametrized failure status.

    Expected:
        - The result is ``None`` and ``radio.now_us`` is 1000.
    """
    device, phy = endpoints
    radio = BabbleSimRadio()
    radio.connection = device

    async def respond():
        await phy.receive(HEADER.size + RX.size)
        await phy.send(HEADER.pack(RX_END) + RX_DONE.pack(status, 0, 1000, 1000, 0))

    result, _ = await asyncio.gather(radio.receive(37, 1000), respond())
    assert result is None and radio.now_us == 1000


@pytest.mark.asyncio
async def test_coded_rx_keeps_reservation_deadline_through_fec2(endpoints):
    """An acquired Coded packet must yield the radio at the next reservation.

    Steps:
        Accept the Coding Indicator and start receiving the payload. Return a
        CRC error at the reservation deadline with candidate bytes available.

    Expected:
        Both PHY requests and both continuations retain the same deadline.
        The truncated packet is discarded even with bad-CRC reception enabled.
    """
    device, peer = endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    deadline = 600
    pdu = bytes((2, 0))

    async def respond():
        for data, start, sync, end, status in (
            (b'\x00', 1, 376, 400, RxStatus.OK),
            (pdu + crc24(pdu), 401, 401, deadline, RxStatus.CRC_ERROR),
        ):
            assert await peer.receive(HEADER.size) == HEADER.pack(RX_V2_REQUEST)
            request = RX_V2.unpack(await peer.receive(RX_V2.size))
            assert request[:3] == (start, deadline, NEVER)
            if start == 1:
                assert await peer.receive(TIME.size) == TIME.pack(
                    PDU_ADV_ACCESS_ADDRESS
                )
            await peer.send(
                HEADER.pack(RX_V2_ADDRESS)
                + RX_V2_DONE.pack(sync, sync, 0, 0, 0, RxStatus.IN_PROGRESS, len(data))
                + data
            )
            assert await peer.receive(HEADER.size + 2 * TIME.size) == (
                HEADER.pack(RX_V2_CONTINUE) + TIME.pack(deadline) + TIME.pack(NEVER)
            )
            await peer.send(
                HEADER.pack(RX_V2_END)
                + RX_V2_DONE.pack(sync, end, 0, 0, 0, status, len(data))
            )

    packet, _ = await asyncio.gather(
        radio.receive(
            37, 390, phy=Phy.LE_CODED, deadline_us=deadline, accept_bad_crc=True
        ),
        respond(),
    )
    assert packet is None and radio.now_us == deadline
    assert (
        radio.earliest_start_us(0, Phy.LE_1M, transmit=True)
        == deadline + RADIO_SWITCH_TIME_US
    )


@pytest.mark.parametrize(
    'channel,mhz',
    [(37, 2402), (38, 2426), (39, 2480), (10, 2424), (11, 2428), (36, 2478)],
)
def test_radio_channel(channel, mhz):
    """Advertising and data channels map to their BLE carrier frequencies."""
    assert channel_frequency_mhz(channel) == mhz


def test_negative_radio_switch_time_is_rejected():
    """A negative radio switch time is rejected.

    Purpose: Verify ``BabbleSimRadio`` refuses a negative ``switch_time_us``,
    which must be nonnegative.

    Steps:
        1. Construct ``BabbleSimRadio(switch_time_us=-1)``.

    Expected:
        - ``ValueError`` mentioning 'nonnegative' is raised.
    """
    with pytest.raises(ValueError, match='nonnegative'):
        BabbleSimRadio(switch_time_us=-1)


class _Planned(Exception):
    """Ends a request once it has told the loop its plan."""


def test_each_request_tells_the_loop_when_it_returns(blocking_endpoints):
    """Each request tells the loop when it returns to the Link Layer.

    Purpose: Verify that a wait plans its target, a TX its last tick, and an
    RX its start, after which a frame can end it at any time.

    Expected:
        - The loop sees the plans 500, 1127 for the 128 us frame starting at
          1000 us, and 2000.
    """
    device, _ = blocking_endpoints
    radio = BabbleSimRadio()
    radio.connection = device
    plans = []

    class Loop:
        clock = radio.clock

        async def run_due_now(self, plan_us=None):
            plans.append(plan_us)
            raise _Planned

    radio.attach_loop(Loop())

    async def exercise():
        with pytest.raises(_Planned):
            await radio.advance_toward_us(500)
        with pytest.raises(_Planned):
            await radio.transmit(37, bytes(8), start_us=1_000)
        with pytest.raises(_Planned):
            await radio.receive(37, 3_000, start_us=2_000)

    asyncio.run(exercise())
    assert plans == [500, 1_127, 2_000]
