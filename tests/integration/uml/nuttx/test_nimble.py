# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""NuttX NimBLE Battery Service discovery and notifications with Bumble."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import pytest
from tests.integration.uml.common import (
    add_uml_controller,
    open_uml_guest,
    require_bumble,
    require_guest_program,
)
from tests.integration.uml.nuttx.program import start_nuttx

require_bumble()

from bumble import data_types  # noqa: E402
from bumble.core import UUID, AdvertisingData  # noqa: E402
from bumble.device import Peer  # noqa: E402
from bumble.gatt import Characteristic, CharacteristicValue, Service  # noqa: E402
from tests.integration.uml.bumble_peer import (  # noqa: E402
    add_bumble_controller,
    advertising_data,
    open_bumble_host,
    start_advertising,
    wait_for_advertisement,
)

_NIMBLE_ADDRESS = "C0:FF:EE:20:00:01"
_BUMBLE_ADDRESS = "C0:FF:EE:20:01:01"


@pytest.fixture
def open_nimble_peers(topo):
    """Configure the topology and return an opener for ``topo.run(main)``."""
    program = require_guest_program(
        "BSWORLD_UML_NUTTX_NIMBLE_BIN", "/opt/bsworld/nuttx-nimble"
    )
    log_subdir = Path("uml") / "nuttx"
    nimble_controller = add_uml_controller(topo, _NIMBLE_ADDRESS, log_subdir=log_subdir)
    bumble_controller = add_bumble_controller(topo, "bumble", _BUMBLE_ADDRESS)
    topo.set_channel_attenuation(default_db=45.0)

    @asynccontextmanager
    async def open_peers():
        async with AsyncExitStack() as stack:
            nimble = await open_uml_guest(
                stack, topo, nimble_controller, label="nimble", log_subdir=log_subdir
            )
            await start_nuttx(nimble, program)
            bumble = await open_bumble_host(stack, bumble_controller, "bumble")
            yield nimble, bumble

    return open_peers


async def _read_and_subscribe_to_battery(channel, device):
    """Connect to the NuttX peripheral, then read and subscribe to its level."""
    report = await wait_for_advertisement(device, "NuttX NimBLE PRPH")
    connection = await device.connect(report.address)
    try:
        channel.send("connected")
        await channel.receive()
        peer = Peer(connection)
        (service,) = await peer.discover_service(UUID("180F"))
        (level,) = await service.discover_characteristics([UUID("2A19")])
        value = await level.read_value()
        assert len(value) == 1 and 0 <= value[0] <= 100

        notifications = asyncio.Queue()
        await level.subscribe(notifications.put_nowait)
        value = await asyncio.wait_for(notifications.get(), 10.0)
        assert len(value) == 1 and 0 <= value[0] <= 100
    finally:
        await connection.disconnect()


async def test_bumble_discovers_and_subscribes_to_nuttx_battery_service(
    topo, open_nimble_peers
):
    async def main():
        async with open_nimble_peers() as (nimble, bumble):
            await nimble.shell.run("bleprph")
            central = bumble.submit(_read_and_subscribe_to_battery)
            assert await central.receive() == "connected"
            await nimble.wait_log(r"connection established; status=0 handle=\d+")
            central.send("continue")
            await central

    await topo.run(main)


async def _serve_battery(channel, device):
    """Serve the Battery and Alert Notification Services and report writes."""
    writes = asyncio.Queue()
    categories = Characteristic(
        "2A47",
        Characteristic.Properties.READ,
        Characteristic.Permissions.READABLE,
        b"\x01",
    )
    control = Characteristic(
        "2A44",
        Characteristic.Properties.WRITE,
        Characteristic.Permissions.WRITEABLE,
        CharacteristicValue(write=lambda _, value: writes.put_nowait(value)),
    )
    level = Characteristic(
        "2A19",
        Characteristic.Properties.READ | Characteristic.Properties.NOTIFY,
        Characteristic.Permissions.READABLE,
        b"\x49",
    )
    device.add_service(Service("1811", [categories, control]))
    device.add_service(Service("180F", [level]))
    alert_service = bytes(
        AdvertisingData([data_types.CompleteListOf16BitServiceUUIDs([UUID("1811")])])
    )
    advertiser = await start_advertising(
        device, data=advertising_data("Bumble Battery") + alert_service
    )
    try:
        channel.send("advertising")
        channel.send(await writes.get())
        await channel.receive()
        await device.notify_subscribers(level)
        await channel.receive()
    finally:
        if advertiser.enabled:
            await advertiser.stop()
        await advertiser.remove()


async def test_nuttx_discovers_and_subscribes_to_bumble_battery_service(
    topo, open_nimble_peers
):
    async def main():
        async with open_nimble_peers() as (nimble, bumble):
            server = bumble.submit(_serve_battery)
            assert await server.receive() == "advertising"
            await nimble.shell.run("blecent")
            await nimble.wait_log(r"name\(complete\)=Bumble Battery")
            await nimble.wait_log(r"Connection established handle=\d+")
            await nimble.wait_log(
                r"Service discovery complete; status=0 conn_handle=\d+"
            )
            await nimble.wait_log(r"Read complete; status=0 conn_handle=\d+")
            assert await asyncio.wait_for(server.receive(), 10.0) == bytes((99, 100))
            await nimble.wait_log(
                r"Subscribe complete; status=0 conn_handle=\d+ attr_handle=\d+"
            )
            server.send("notify")
            await nimble.wait_log(r"notification data: 73")
            server.send("done")
            await server

    await topo.run(main)
