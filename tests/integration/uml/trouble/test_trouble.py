# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""TrouBLE Linux Battery Service examples running inside UML."""

import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
from shlex import join

from tests.integration.uml.common import (
    add_uml_controller,
    open_uml_guest,
    require_bumble,
    require_guest_program,
)

from bsworld.devices import BSController
from bsworld.topology import BluetoothTopology
from bsworld.uml import UmlGuest

require_bumble()

from bumble.device import Peer  # noqa: E402
from bumble.hci import Address, OwnAddressType  # noqa: E402
from bumble.profiles.battery_service import (  # noqa: E402
    BatteryService,
    BatteryServiceProxy,
)
from tests.integration.uml.bumble_peer import (  # noqa: E402
    BumbleHost,
    add_bumble_controller,
    advertising_data,
    open_bumble_host,
    wait_for_advertisement,
)

_TROUBLE_CONTROLLER_ADDRESS = "C0:FF:EE:30:00:01"
_BUMBLE_CONTROLLER_ADDRESS = "C0:FF:EE:30:01:01"
# The upstream central's accept list targets the peripheral example's address.
_BAS_PERIPHERAL_ADDRESS = "FF:E4:05:1A:8F:FF"
_LOG_SUBDIR = Path("uml") / "trouble"


def _configure_topology(
    topo: BluetoothTopology, bumble_role: str
) -> tuple[BSController, BSController]:
    trouble_ctl = add_uml_controller(
        topo, _TROUBLE_CONTROLLER_ADDRESS, log_subdir=_LOG_SUBDIR
    )
    bumble_ctl = add_bumble_controller(topo, bumble_role, _BUMBLE_CONTROLLER_ADDRESS)
    topo.set_channel_attenuation(default_db=45.0)
    return trouble_ctl, bumble_ctl


async def _open_peers(
    stack: AsyncExitStack,
    topo: BluetoothTopology,
    controllers: tuple[BSController, BSController],
    bumble_role: str,
    *,
    bumble_address: str = _BUMBLE_CONTROLLER_ADDRESS,
) -> tuple[UmlGuest, BumbleHost]:
    trouble_ctl, bumble_ctl = controllers
    trouble = await open_uml_guest(
        stack, topo, trouble_ctl, label="trouble", log_subdir=_LOG_SUBDIR
    )
    bumble = await open_bumble_host(
        stack, bumble_ctl, bumble_role, address=bumble_address
    )
    return trouble, bumble


async def _run_example(guest: UmlGuest, program: Path) -> None:
    command = join((str(program), "0"))
    await guest.shell.run(
        f"hciconfig hci0 down && RUST_LOG=info RUST_LOG_STYLE=never exec {command}"
    )


async def _read_battery_level(channel, device) -> None:
    """Connect to the TrouBLE peripheral, then read and subscribe to its level."""
    report = await wait_for_advertisement(device, "Trouble Example")
    assert report.address == Address(_BAS_PERIPHERAL_ADDRESS)
    connection = await device.connect(
        report.address, own_address_type=OwnAddressType.PUBLIC, timeout=15.0
    )
    try:
        channel.send("connected")
        await channel.receive()
        service = await Peer(connection).discover_service_and_create_proxy(
            BatteryServiceProxy
        )
        assert service is not None
        assert 1 <= await service.battery_level.read_value() <= 100

        notifications: asyncio.Queue[int] = asyncio.Queue()
        await service.battery_level.subscribe(notifications.put_nowait)
        first = await asyncio.wait_for(notifications.get(), timeout=10.0)
        second = await asyncio.wait_for(notifications.get(), timeout=10.0)
        assert 1 <= first < 100
        assert second == first + 1
    finally:
        await connection.disconnect()


async def _serve_battery_level(channel, device) -> None:
    """Serve the Battery Service; notify each level that ``main()`` sends."""
    battery_level = 73
    service = BatteryService(lambda _: battery_level)
    device.add_service(service)
    await device.start_advertising(
        own_address_type=OwnAddressType.RANDOM,
        advertising_data=advertising_data("Bumble Battery"),
    )
    try:
        channel.send("advertising")
        while (level := await channel.receive()) is not None:
            battery_level = level
            await device.notify_subscribers(
                service.battery_level_characteristic, battery_level
            )
    finally:
        await device.stop_advertising()


async def test_bumble_reads_and_subscribes_to_trouble_battery_service(
    topo: BluetoothTopology,
) -> None:
    program = require_guest_program(
        "BSWORLD_UML_TROUBLE_PERIPHERAL_BIN", "/opt/bsworld/trouble/ble_bas_peripheral"
    )
    controllers = _configure_topology(topo, "central")

    async def main() -> None:
        async with AsyncExitStack() as stack:
            trouble, bumble = await _open_peers(stack, topo, controllers, "central")
            await _run_example(trouble, program)
            await trouble.wait_log(r"\[adv\] advertising$")

            central = bumble.submit(_read_battery_level)
            assert await central.receive() == "connected"
            await trouble.wait_log(r"\[adv\] connection established$")
            central.send("continue")
            await central

    await topo.run(main)


async def test_trouble_reads_and_subscribes_to_bumble_battery_service(
    topo: BluetoothTopology,
) -> None:
    program = require_guest_program(
        "BSWORLD_UML_TROUBLE_CENTRAL_BIN", "/opt/bsworld/trouble/ble_bas_central"
    )
    controllers = _configure_topology(topo, "peripheral")

    async def main() -> None:
        async with AsyncExitStack() as stack:
            trouble, bumble = await _open_peers(
                stack,
                topo,
                controllers,
                "peripheral",
                bumble_address=_BAS_PERIPHERAL_ADDRESS,
            )
            peripheral = bumble.submit(_serve_battery_level)
            assert await peripheral.receive() == "advertising"
            await _run_example(trouble, program)
            # The example subscribes before its first read.
            await trouble.wait_log(r"Read value: 73$")
            peripheral.send(74)
            await trouble.wait_log(r"Got notification: \[74\] \(val: 74\)$")
            peripheral.send(None)
            await peripheral

    await topo.run(main)
