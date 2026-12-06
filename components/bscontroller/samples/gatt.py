# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Discover, read and subscribe to a Battery Service over a real LE connection."""

import asyncio

from bumble import data_types, hci
from bumble.core import AdvertisingData
from bumble.device import Connection, Device, Peer
from bumble.gatt import Characteristic
from bumble.profiles.battery_service import BatteryService, BatteryServiceProxy

from . import runtime


async def peripheral(device, addresses):
    """Serve a Battery Service at 100 %. Once the Central subscribes, change the
    level to 42 % and notify it. Return when the Central disconnects."""
    level = 100
    service = BatteryService(lambda _: level)
    device.add_service(service)
    subscribed = asyncio.Event()
    service.battery_level_characteristic.on(
        Characteristic.EVENT_SUBSCRIPTION, lambda *_: subscribed.set()
    )
    connected = asyncio.get_running_loop().create_future()
    device.once(Device.EVENT_CONNECTION, connected.set_result)
    await device.start_advertising(
        own_address_type=hci.OwnAddressType.PUBLIC,
        advertising_data=bytes(
            AdvertisingData([data_types.CompleteLocalName(device.name)])
        ),
    )
    connection = await connected
    disconnected = asyncio.Event()
    connection.once(Connection.EVENT_DISCONNECTION, lambda _: disconnected.set())
    await subscribed.wait()
    level = 42
    await device.notify_subscribers(service.battery_level_characteristic, level)
    await disconnected.wait()


async def central(device, addresses):
    """Read the Peripheral's battery level, subscribe to it, and read it again
    after the notification."""
    connection = await device.connect(
        addresses['peripheral'], own_address_type=hci.OwnAddressType.PUBLIC
    )
    try:
        battery = await Peer(connection).discover_service_and_create_proxy(
            BatteryServiceProxy
        )
        assert battery is not None, 'Battery Service was not discovered'
        first = await battery.battery_level.read_value()
        notifications = asyncio.Queue()
        await battery.battery_level.subscribe(notifications.put_nowait)
        notified = await notifications.get()
        last = await battery.battery_level.read_value()
    finally:
        await connection.disconnect()
    assert (first, notified, last) == (100, 42, 42)
    return {'connections': 1, 'notifications': 1, 'gatt_reads': 2}


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
