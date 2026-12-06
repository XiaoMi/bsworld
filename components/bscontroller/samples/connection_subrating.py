# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Negotiate an LE subrate and read a GATT characteristic on the updated connection."""

import asyncio

from bumble import hci
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    Connection,
    Device,
    Peer,
)
from bumble.profiles.battery_service import BatteryService, BatteryServiceProxy

from . import runtime


async def enable_subrating(device):
    await device.send_sync_command(
        hci.HCI_LE_Set_Host_Feature_Command(
            bit_number=hci.LeFeature.CONNECTION_SUBRATING_HOST_SUPPORT,
            bit_value=1,
        )
    )


async def peripheral(device, addresses):
    """Serve a Battery Service at 42 %. Return when the Central disconnects."""
    await enable_subrating(device)
    device.add_service(BatteryService(lambda _: 42))
    connected = asyncio.get_running_loop().create_future()
    device.once(Device.EVENT_CONNECTION, connected.set_result)
    await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=True
            ),
            own_address_type=hci.OwnAddressType.PUBLIC,
        )
    )
    connection = await connected
    disconnected = asyncio.Event()
    connection.once(Connection.EVENT_DISCONNECTION, lambda _: disconnected.set())
    await disconnected.wait()


async def central(device, addresses):
    """Subrate the connection by three, then read the Peripheral's battery level."""
    await enable_subrating(device)
    connection = await device.connect(
        addresses['peripheral'], own_address_type=hci.OwnAddressType.PUBLIC
    )
    try:
        # A factor of three spaces the regular connection events three intervals apart.
        await connection.update_subrate(
            subrate_min=3,
            subrate_max=3,
            max_latency=0,
            continuation_number=1,
            supervision_timeout=5_000,
        )
        assert connection.parameters.subrate_factor == 3
        battery = await Peer(connection).discover_service_and_create_proxy(
            BatteryServiceProxy
        )
        assert battery is not None, 'Battery Service was not discovered'
        level = await battery.battery_level.read_value()
    finally:
        await connection.disconnect()
    assert level == 42
    return {
        'connection_interval_ms': connection.parameters.connection_interval,
        'subrate_factor': connection.parameters.subrate_factor,
        'battery_level': level,
    }


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
