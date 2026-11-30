# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Translate LE Coded frames to the BabbleSim BLE modem's two transactions."""

from collections.abc import Callable

from .device import PhyConnection, Reception
from .protocol import Modulation

_LE_1M_BITRATE_BPS = 1_000_000
_CI = {2: b'\x01', 8: b'\x00'}
_CODING = {value: coding for coding, value in _CI.items()}


async def transmit_coded(
    connection: PhyConnection,
    packet: bytes,
    *,
    start_us: int,
    fec1_end_us: int,
    end_us: int,
    address: int,
    frequency_mhz: float,
    coding: int,
    power_dbm: float,
    on_time: Callable[[int], None],
) -> None:
    """Send CI at S=8, then send the frame at the selected rate."""
    if not isinstance(coding, int) or coding not in _CI:
        raise ValueError('LE Coded requires S=2 or S=8')
    for payload, start, end, rate in (
        (_CI[coding], start_us, fec1_end_us, 8),
        (packet, fec1_end_us, end_us, coding),
    ):
        on_time(
            await connection.transmit_frame(
                payload,
                start_us=start,
                end_us=end,
                address=address,
                modulation=Modulation.LE_CODED,
                frequency_mhz=frequency_mhz,
                power_dbm=power_dbm,
                coding=rate,
            )
        )


async def receive_coded(
    connection: PhyConnection,
    *,
    start_us: int,
    until_us: int,
    deadline_us: int,
    address: int,
    frequency_mhz: float,
    sync_us: int,
    header_us: int,
    packet_size: tuple[int, int],
    on_time: Callable[[int], None],
) -> tuple[Reception, int] | None:
    """Read CI and continue with a prelocked reception at the indicated rate."""
    minimum, maximum = packet_size

    async def receive_part(start: int, coding: int, *, prelocked: bool) -> Reception:
        result = await connection.receive_frame_v2(
            start_us=start,
            until_us=until_us,
            deadline_us=deadline_us,
            address=address,
            modulation=Modulation.LE_CODED,
            frequency_mhz=frequency_mhz,
            sync_us=0 if prelocked else sync_us,
            header_us=header_us * (coding if prelocked else 1),
            bitrate=_LE_1M_BITRATE_BPS // coding,
            coding=coding,
            prelocked=prelocked,
            max_packet_size=maximum,
        )
        on_time(result.last_us)
        return result

    first = await receive_part(start_us, 8, prelocked=False)
    coding = _CODING.get(first.packet)
    if not first.crc_ok or coding is None or first.last_us + 1 >= deadline_us:
        return None
    result = await receive_part(first.last_us + 1, coding, prelocked=True)
    if (
        not result.has_frame
        or result.size < minimum
        or result.size != len(result.packet)
    ):
        return None
    return result._replace(address_us=first.address_us), coding
