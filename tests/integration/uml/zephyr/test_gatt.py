# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Discover, read and subscribe to attributes over GATT."""

from tests.integration.uml.common import require_bumble

require_bumble()

from bumble.gatt import Characteristic, Service  # noqa: E402
from tests.integration.uml.zephyr.gatt import verify_notification  # noqa: E402
from tests.integration.uml.zephyr.peer import connect, disconnect  # noqa: E402

_PAYLOAD = bytes(range(200))


async def _pair(device, connection) -> None:
    await connection.pair()


async def test_shell_server_encrypted_notifications(zephyr):
    async def main(peer):
        await peer.shell.shell.run("gatt register")
        await peer.shell.wait_log("Registered test vendor service")
        connection = await connect(peer)
        await peer.bumble.call(_pair, connection)
        await peer.shell.wait_log(r"Security changed: .* level 2")
        await verify_notification(peer, connection, _PAYLOAD)
        await disconnect(peer, connection)

    await zephyr.run(main)


async def _add_battery_service(device) -> int:
    """Serve a Battery Level of 100; return the characteristic's handle."""
    characteristic = Characteristic(
        "2A19",
        Characteristic.Properties.READ,
        Characteristic.Permissions.READABLE,
        b"\x64",
    )
    device.add_service(Service("180F", [characteristic]))
    return characteristic.handle


async def test_shell_client_reads_bumble_server(zephyr):
    async def main(peer):
        handle = await peer.bumble.call(_add_battery_service)
        connection = await connect(peer, shell_central=True)
        await peer.shell.shell.run("gatt discover")
        await peer.shell.wait_log("Discover complete")
        await peer.shell.shell.run(f"gatt read {handle:x}")
        await peer.shell.wait_log("Read complete: err 0x00 length 1")
        await peer.shell.wait_log(r"00000000:\s+64\b")
        await disconnect(peer, connection)

    await zephyr.run(main)
