# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Translate LE Coded frames to the BabbleSim BLE modem's two transactions."""

from collections.abc import Callable

from .device import PhyConnection, Reception
from .protocol import Modulation

_LE_1M_BITRATE_BPS = 1_000_000
_CI = {2: b'\x01', 8: b'\x00'}
# FEC block 2 has no preamble or access address, so no receiver can acquire
# it; the BabbleSim nRF radio models send it at this invalid address too.
_FEC2_ADDRESS = 0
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
    """Send ``address`` and CI at S=8, then the frame at the selected rate.

    Only the first part carries the access address: a receiver locks on to
    FEC block 1 and follows the frame into block 2 (Core Vol 6, Part B,
    2.2). An abort at a pause of the first part also ends the transmission.
    """
    if not isinstance(coding, int) or coding not in _CI:
        raise ValueError('LE Coded requires S=2 or S=8')
    for payload, start, end, phy_address, rate in (
        (_CI[coding], start_us, fec1_end_us, address, 8),
        (packet, fec1_end_us, end_us, _FEC2_ADDRESS, coding),
    ):
        if start >= connection.abort_us:
            return
        on_time(
            await connection.transmit_frame(
                payload,
                start_us=start,
                end_us=end,
                address=phy_address,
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

    while True:
        first = await receive_part(start_us, 8, prelocked=False)
        next_us = first.last_us + 1
        abort_us = min(deadline_us, connection.abort_us)
        if next_us >= abort_us:
            return None
        coding = _CODING.get(first.packet)
        if first.crc_ok and coding is not None:
            break
        # A CI with bit errors, or from a transmitter that lets FEC2 be
        # acquired, starts no frame: look for the next one while the search
        # window is open.
        if not start_us < next_us < until_us:
            return None
        start_us = next_us
    result = await receive_part(next_us, coding, prelocked=True)
    if (
        not result.has_frame
        or result.size < minimum
        or result.size != len(result.packet)
    ):
        return None
    return result._replace(address_us=first.address_us), coding


__all__ = ['receive_coded', 'transmit_coded']
