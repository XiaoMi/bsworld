# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Bumble Hosts on BabbleSim alone: the setup check of the README.

An advertiser and a passive scanner run as in-thread Hosts of their own
Controllers. The scanner must find the advertiser, and the captures must
agree: the scanner received only what the advertiser sent, and the shared
Ellisys trace lists the advertiser's transmissions.
"""

import asyncio
import os
import struct
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

import pytest

from bsworld.bumble import open_bumble_host
from bsworld.env import UNIX_EPOCH

pytestmark = pytest.mark.skipif(
    not os.environ.get("BSIM_OUT_PATH"),
    reason="set BSIM_OUT_PATH to a BabbleSim build to run this suite",
)

ADVERTISER = "F0:F1:F2:F3:F4:01"
# The advertising Access Address, as the radio capture stores it.
ADVERTISING_ACCESS_ADDRESS = bytes.fromhex("d6be898e")


async def advertise(channel, device):
    """Advertise until ``main()`` asks to stop."""
    await device.start_advertising(
        advertising_interval_min=100, advertising_interval_max=100
    )
    channel.send("advertising")
    await channel.receive()
    await device.stop_advertising()


async def first_advertiser(channel, device):
    """Scan passively until a device advertises; return its address."""
    found = asyncio.get_running_loop().create_future()

    def on_advertisement(advertisement):
        if not found.done():
            found.set_result(advertisement)

    device.on("advertisement", on_advertisement)
    await device.start_scanning(active=False, filter_duplicates=False)
    channel.send("scanning")
    advertisement = await found
    await device.stop_scanning()
    return advertisement.address.to_string(with_type_qualifier=False)


def air_packets(path: Path, direction: int) -> list[tuple[int, int, bytes]]:
    """The ``(time_us, rf_channel, packet)`` records of a radio capture.

    ``direction`` is 2 for transmitted and 1 for received packets.
    """
    packets = []
    with path.open("rb") as capture:
        while prefix := capture.read(8):
            kind, length = struct.unpack("<II", prefix)
            data = capture.read(length - 12)
            assert struct.unpack("<I", capture.read(4)) == (length,)
            if kind != 6:  # An Enhanced Packet Block.
                continue
            _, high, low, size, wire_size = struct.unpack_from("<IIIII", data)
            assert size == wire_size
            options = 20 + ((size + 3) & ~3)
            if struct.unpack_from("<HHI", data, options) != (2, 4, direction):
                continue
            frame = data[20 : 20 + size]
            assert frame[10:14] == ADVERTISING_ACCESS_ADDRESS
            packets.append(((high << 32) | low, frame[0], frame[14:]))
    return packets


async def test_bumble_scanner_finds_bumble_advertiser(topo):
    pytest.importorskip("bumble", reason="install bsworld[bumble] to run this test")
    advertiser = topo.add_controller(public_address=ADVERTISER)
    scanner = topo.add_controller(log_subdir="observer")
    await topo.start()

    async def main():
        async with AsyncExitStack() as stack:
            host = await open_bumble_host(stack, advertiser, "advertiser")
            advertising = host.submit(advertise)
            assert await advertising.receive() == "advertising"
            host = await open_bumble_host(stack, scanner, "scanner")
            scanning = host.submit(first_advertiser)
            assert await scanning.receive() == "scanning"
            address = await asyncio.wait_for(scanning, timeout=10)
            advertising.send("stop")
            await advertising
            return address

    assert await topo.run(main) == ADVERTISER
    # BSWorld runs the PHY without its own dumps.
    results = topo.env.bsim_dir / "results" / topo.sim_id
    assert not list(results.glob("*.csv"))
    await topo.stop()

    log = topo.test_log_dir
    transmitted = air_packets(log / "controllers" / "hci0" / "radio0.pcapng", 2)
    received = air_packets(log / "observer" / "radio1.pcapng", 1)
    assert received and set(received) <= set(transmitted)
    trace = log / "babblesim" / "ellisys.bttrp"
    # Convert PCAPNG timestamps to elapsed simulation time for Ellisys.
    start_us = (topo.env.wall_clock_start - UNIX_EPOCH) // timedelta(microseconds=1)
    assert trace.read_text().splitlines()[4:] == [
        f"Item time={(time_us - start_us) * 1000} aa=0x8E89BED6 rssi=-40 "
        f"rfchannel={channel} "
        f'phy=1Mbps rawdata="{packet.hex(" ").upper()}"'
        for time_us, channel, packet in sorted(transmitted)
    ]
