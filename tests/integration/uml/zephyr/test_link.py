# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise Link Layer control procedures with Zephyr and Bumble."""

import asyncio
import struct

from tests.integration.uml.common import require_bumble

require_bumble()

from bumble import hci  # noqa: E402
from tests.integration.uml.zephyr.gatt import verify_notification  # noqa: E402
from tests.integration.uml.zephyr.peer import TIMEOUT, connect, disconnect  # noqa: E402


async def _set_data_length(device, connection) -> None:
    await connection.set_data_length(200, 1704)


async def _update_parameters(device, connection) -> None:
    await connection.update_parameters(40, 40, 0, 4000)


async def _wait_for_parameters_update(channel, device, connection):
    """Report ``"watching"``, then return the updated connection parameters."""
    updated = asyncio.Event()
    connection.once(connection.EVENT_CONNECTION_PARAMETERS_UPDATE, updated.set)
    channel.send("watching")
    await asyncio.wait_for(updated.wait(), TIMEOUT)
    parameters = connection.parameters
    return (
        parameters.connection_interval,
        parameters.peripheral_latency,
        parameters.supervision_timeout,
    )


async def test_shell_link_layer_updates(zephyr):
    async def main(peer):
        connection = await connect(peer)
        for mask, phy in ((2, "LE 2M"), (4, "LE Coded"), (1, "LE 1M")):
            await peer.shell.shell.run(f"bt phy-update {mask}")
            await peer.shell.wait_log(rf"LE PHY updated: TX PHY {phy}, RX PHY {phy}")
        await peer.shell.shell.run("bt data-len-update 251")
        await peer.shell.wait_log(r"LE data len updated: TX \(len: 251 ")
        await peer.shell.shell.run("bt data-len-update 27")
        await peer.shell.wait_log(r"LE data len updated: TX \(len: 27 ")
        await peer.bumble.call(_set_data_length, connection)
        await peer.shell.wait_log(r"LE data len updated: .*RX \(len: 200 ")
        await peer.bumble.call(_update_parameters, connection)
        await peer.shell.wait_log(r"LE conn param updated: int 0x0020 lat 0 to 400")

        update = peer.bumble.submit(_wait_for_parameters_update, connection)
        assert await update.receive() == "watching"
        await peer.shell.shell.run("bt conn-update 0030 0030 1 0190")
        await peer.shell.wait_log(r"LE conn param updated: int 0x0030 lat 1 to 400")
        assert await update == (60, 1, 4000)
        await disconnect(peer, connection)

    await zephyr.run(main)


async def _read_channel_map(device, connection) -> bytes:
    # Bumble exposes the opcode without a typed command for LE Read Channel Map.
    complete = await device.send_sync_command_raw(
        hci.HCI_Command(
            struct.pack("<H", connection.handle),
            op_code=hci.HCI_LE_READ_CHANNEL_MAP_COMMAND,
        )
    )
    status, handle, channel_map = struct.unpack(
        "<BH5s", complete.return_parameters.data
    )
    assert status == hci.HCI_ErrorCode.SUCCESS
    assert handle == connection.handle
    return channel_map


async def test_shell_updates_channel_map_and_preserves_data(zephyr):
    async def main(peer):
        await peer.shell.shell.run("gatt register")
        await peer.shell.wait_log("Registered test vendor service")
        connection = await connect(peer, shell_central=True)
        all_channels = bytes.fromhex("ffffffff1f")
        assert await peer.bumble.call(_read_channel_map, connection) == all_channels
        await peer.shell.shell.run("bt channel-map 0000ff00ff")
        await peer.shell.wait_log("Channel map set")
        expected_map = bytes.fromhex("ff00ff0000")
        async with asyncio.timeout(TIMEOUT):
            while await peer.bumble.call(_read_channel_map, connection) != expected_map:
                await asyncio.sleep(0.020)
        await verify_notification(peer, connection, bytes(range(200)))
        await disconnect(peer, connection)

    await zephyr.run(main)
