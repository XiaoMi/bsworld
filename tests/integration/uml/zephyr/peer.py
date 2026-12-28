# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Connection helpers for Zephyr and Bumble integration tests.

``peer.bumble`` is a ``BumbleHost``; functions here that take a ``device`` run
on its Controller's loop.
"""

import asyncio

from tests.integration.uml.common import require_bumble
from tests.integration.uml.zephyr.shell import shell_identity

require_bumble()

from bumble import hci  # noqa: E402
from bumble.device import Connection  # noqa: E402
from tests.integration.uml.bumble_peer import advertise, advertising_data  # noqa: E402

TIMEOUT = 30
BUMBLE_ADDRESS = "P:F0:F1:F2:F3:F4:01"
PERIODIC_ADVERTISER_ADDRESS = "F0:F1:F2:F3:F4:03"


def bumble_address(shell_address: str) -> hci.Address:
    """Convert a shell "P:" or "R:" address into a typed Bumble address."""
    kind = (
        hci.AddressType.RANDOM_DEVICE
        if shell_address.startswith("R:")
        else hci.AddressType.PUBLIC_DEVICE
    )
    return hci.Address(shell_address[2:], kind)


async def wait_for_connection(channel, device) -> Connection:
    """Report ``"listening"``, then return the next connection."""
    connected = asyncio.get_running_loop().create_future()
    device.once("connection", connected.set_result)
    channel.send("listening")
    return await connected


async def listen_for_connection(peer):
    """Start ``wait_for_connection`` on the Bumble peer; return once listening."""
    task = peer.bumble.submit(wait_for_connection)
    assert await task.receive() == "listening"
    return task


async def _connect(device, address):
    return await device.connect(
        address, own_address_type=hci.OwnAddressType.PUBLIC, timeout=TIMEOUT
    )


async def connect(peer, *, shell_central=False):
    shell, bumble = peer.shell, peer.bumble
    if shell_central:
        accepted = await listen_for_connection(peer)
        await advertise(
            peer.stack, bumble, connectable=True, data=advertising_data("Bumble peer")
        )
        await shell.shell.run(f"bt connect {BUMBLE_ADDRESS}")
        connection = await asyncio.wait_for(accepted, TIMEOUT)
    else:
        address = await shell_identity(shell)
        await shell.shell.run("bt advertise on identity")
        await shell.wait_log("Advertising started")
        connection = await bumble.call(_connect, bumble_address(address))
    await shell.wait_log("Connected: ")
    return connection


async def _wait_for_disconnection(channel, device, connection):
    disconnected = asyncio.get_running_loop().create_future()
    connection.once(Connection.EVENT_DISCONNECTION, disconnected.set_result)
    channel.send("watching")
    return await disconnected


async def disconnect(peer, connection):
    watch = peer.bumble.submit(_wait_for_disconnection, connection)
    assert await watch.receive() == "watching"
    await peer.shell.shell.run("bt disconnect")
    await peer.shell.wait_log(r"Disconnected: .*reason 0x16")
    assert await asyncio.wait_for(watch, TIMEOUT) == 0x13
