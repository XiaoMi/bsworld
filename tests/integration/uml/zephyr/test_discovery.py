# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Interoperate with a Zephyr observer or advertiser."""

import asyncio

import pytest
from tests.integration.uml.common import require_bumble
from tests.integration.uml.zephyr.shell import shell_identity

require_bumble()

from bumble import hci  # noqa: E402
from bumble.device import ConnectionParametersPreferences  # noqa: E402
from tests.integration.uml.bumble_peer import (  # noqa: E402
    advertise,
    advertising_data,
    scan_for,
)
from tests.integration.uml.zephyr.peer import (  # noqa: E402
    BUMBLE_ADDRESS,
    TIMEOUT,
    bumble_address,
    disconnect,
    listen_for_connection,
)


@pytest.mark.parametrize("active", [False, True], ids=["passive", "active"])
async def test_shell_scans_bumble(zephyr, active):
    async def main(peer):
        await advertise(
            peer.stack,
            peer.bumble,
            connectable=active,
            data=advertising_data("Bumble peer") if not active else b"\x02\x01\x06",
            scan_response_data=(
                advertising_data("Bumble peer") if active else b"\x03\xffBS"
            ),
        )
        await peer.shell.shell.run("bt scan on" if active else "bt scan passive")
        event, flags = (4, "C:1 S:1 D:0 SR:1") if active else (2, "C:0 S:1 D:0 SR:0")
        await peer.shell.wait_log(
            rf"\[DEVICE\]: {BUMBLE_ADDRESS}, AD evt type {event},.*Bumble peer {flags}"
        )
        await peer.shell.shell.run("bt scan off")
        await peer.shell.wait_log("Scan successfully stopped")

    await zephyr.run(main)


async def test_bumble_scans_shell(zephyr):
    async def main(peer):
        await peer.shell.shell.run("bt advertise on identity")
        await peer.shell.wait_log("Advertising started")
        scan = await scan_for(
            peer.bumble, name="BSWorld shell", active=True, timeout=TIMEOUT
        )
        report = await scan
        assert report.is_connectable

    await zephyr.run(main)


async def test_shell_filter_accept_list_connects_bumble(zephyr):
    async def main(peer):
        accepted = await listen_for_connection(peer)
        await advertise(
            peer.stack,
            peer.bumble,
            connectable=True,
            data=advertising_data("Bumble peer"),
        )
        await peer.shell.shell.run(f"bt fal-add {BUMBLE_ADDRESS}")
        await peer.shell.shell.run("bt fal-connect on")
        connection = await asyncio.wait_for(accepted, TIMEOUT)
        await peer.shell.wait_log(f"Connected: {BUMBLE_ADDRESS}")
        await disconnect(peer, connection)

    await zephyr.run(main)


async def _connect_coded(device, address):
    return await device.connect(
        address,
        connection_parameters_preferences={
            hci.Phy.LE_CODED: ConnectionParametersPreferences()
        },
        timeout=TIMEOUT,
    )


async def test_shell_coded_advertising_connects_bumble(zephyr):
    async def main(peer):
        address = await shell_identity(peer.shell)
        await peer.shell.shell.run("bt adv-create conn-nscan ext-adv coded identity")
        await peer.shell.wait_log("Created adv id: 0")
        await peer.shell.shell.run("bt adv-start")
        await peer.shell.wait_log(r"Advertiser\[0\].* set started")
        connection = await peer.bumble.call(_connect_coded, bumble_address(address))
        await peer.shell.wait_log("Connected: ")
        await peer.shell.shell.run("bt info")
        await peer.shell.wait_log("LE PHY: TX PHY LE Coded, RX PHY LE Coded")
        await peer.shell.shell.run("bt phy-update 2")
        await peer.shell.wait_log("LE PHY updated: TX PHY LE 2M, RX PHY LE 2M")
        await disconnect(peer, connection)

    await zephyr.run(main)
