# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""LE Coded modem transactions over the PHY transport."""

import asyncio
import os

import pytest

from bs2g4phy import NEVER, Modulation, RxStatus
from bs2g4phy.ble import receive_coded, transmit_coded
from bs2g4phy.protocol import (
    HEADER,
    RX_V2,
    RX_V2_ADDRESS,
    RX_V2_CONTINUE,
    RX_V2_DONE,
    RX_V2_END,
    RX_V2_REQUEST,
    TIME,
    TX_END,
    TX_V2,
    TX_V2_REQUEST,
)

ADDRESS = 0x8E89BED6
FREQUENCY_MHZ = 2402
START, FEC1_END, END = 100, 476, 600
FRAME = b'12345'


async def transmit(device, coding, times):
    async with device.request():
        await transmit_coded(
            device,
            FRAME,
            start_us=START,
            fec1_end_us=FEC1_END,
            end_us=END,
            address=ADDRESS,
            frequency_mhz=FREQUENCY_MHZ,
            coding=coding,
            power_dbm=4,
            on_time=times.append,
        )


@pytest.mark.parametrize('coding,ci', [(2, b'\x01'), (8, b'\x00')])
async def test_transmit_coded_sends_fec1_at_s8_and_fec2_at_the_selected_rate(
    endpoints, coding, ci
):
    """FEC block 1 carries the access address; block 2 has none to acquire."""
    device, phy = endpoints
    times = []
    segments = [(ci, START, FEC1_END, ADDRESS, 8), (FRAME, FEC1_END, END, 0, coding)]

    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        tasks.create_task(transmit(device, coding, times))
        for payload, start, end, address, rate in segments:
            assert await phy.receive(HEADER.size) == HEADER.pack(TX_V2_REQUEST)
            request = TX_V2.unpack(await phy.receive(TX_V2.size))
            assert request[:5] == (start, end - 1, start, end - 1, address)
            assert request[7:] == (Modulation.LE_CODED, 512, 1024, rate, len(payload))
            assert await phy.receive(len(payload)) == payload
            await phy.send(HEADER.pack(TX_END) + TIME.pack(end - 1))

    assert times == [FEC1_END - 1, END - 1]


@pytest.mark.parametrize('coding', [0, 4, 2.0])
async def test_transmit_coded_rejects_an_invalid_rate_before_writing(endpoints, coding):
    device, phy = endpoints
    times = []

    with pytest.raises(ValueError, match='requires S=2 or S=8'):
        await transmit(device, coding, times)

    assert times == []
    with pytest.raises(BlockingIOError):
        os.read(phy.read_fd, 1)


@pytest.mark.parametrize(
    'coding,ci,status',
    [(2, b'\x01', RxStatus.OK), (8, b'\x00', RxStatus.CRC_ERROR)],
)
async def test_receive_coded_uses_ci_to_set_up_the_prelocked_reception(
    endpoints, coding, ci, status
):
    device, phy = endpoints
    times = []
    until, deadline, address_end = 800, 750, 435

    async def receive():
        async with device.request():
            return await receive_coded(
                device,
                start_us=START,
                until_us=until,
                deadline_us=deadline,
                address=ADDRESS,
                frequency_mhz=FREQUENCY_MHZ,
                sync_us=336,
                header_us=16,
                packet_size=(5, 10),
                on_time=times.append,
            )

    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(receive())
        for prelocked, payload, rate, found, last, verdict in (
            (False, ci, 8, address_end, FEC1_END - 1, RxStatus.OK),
            (True, FRAME, coding, FEC1_END, END - 1, status),
        ):
            assert await phy.receive(HEADER.size) == HEADER.pack(RX_V2_REQUEST)
            request = RX_V2.unpack(await phy.receive(RX_V2.size))
            assert request[:4] == (
                FEC1_END if prelocked else START,
                deadline,
                NEVER,
                1 if prelocked else until - START,
            )
            assert request[5] == (500_000 if rate == 2 else 125_000)
            assert request[9:12] == (
                rate,
                0 if prelocked else 336,
                16 * rate if prelocked else 16,
            )
            assert request[15:] == (int(prelocked), 0, int(not prelocked))
            if not prelocked:
                assert await phy.receive(TIME.size) == TIME.pack(ADDRESS)
            await phy.send(
                HEADER.pack(RX_V2_ADDRESS)
                + RX_V2_DONE.pack(
                    found, last, ADDRESS, rate, 0, RxStatus.IN_PROGRESS, len(payload)
                )
                + payload
            )
            assert await phy.receive(HEADER.size + 2 * TIME.size) == (
                HEADER.pack(RX_V2_CONTINUE) + TIME.pack(deadline) + TIME.pack(NEVER)
            )
            await phy.send(
                HEADER.pack(RX_V2_END)
                + RX_V2_DONE.pack(found, last, ADDRESS, rate, 0, verdict, len(payload))
            )

    result, rate = pending.result()
    assert rate == coding
    assert (result.packet, result.address_us, result.last_us, result.status) == (
        FRAME,
        address_end,
        END - 1,
        status,
    )
    assert times == [FEC1_END - 1, END - 1]
