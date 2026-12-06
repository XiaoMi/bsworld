# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""A Bumble Central reads and subscribes to several peripherals at once."""

import asyncio
from contextlib import AsyncExitStack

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
    """Connect to each Peripheral in turn, read and subscribe to its battery level.
    Once every link is up, check each Peripheral's notification and read the level
    again."""
    peers = [address for name, address in addresses.items() if name != 'central']
    async with AsyncExitStack() as stack:
        links = []
        for address in peers:
            connection = await device.connect(
                address, own_address_type=hci.OwnAddressType.PUBLIC
            )
            stack.push_async_callback(connection.disconnect)
            battery = await Peer(connection).discover_service_and_create_proxy(
                BatteryServiceProxy
            )
            assert battery is not None, f'Battery Service missing on {address}'
            assert await battery.battery_level.read_value() == 100
            notifications = asyncio.Queue()
            await battery.battery_level.subscribe(notifications.put_nowait)
            links.append((battery, notifications))

        assert len(device.connections) == len(peers)
        levels = [
            (await notifications.get(), await battery.battery_level.read_value())
            for battery, notifications in links
        ]
    assert levels == [(42, 42)] * len(peers)
    return {
        'connections': len(peers),
        'notifications': len(peers),
        'gatt_reads': 2 * len(peers),
    }


def main():
    parser = runtime.argument_parser(__doc__)
    parser.add_argument('--peripherals', type=runtime.positive_int, default=3)
    args = parser.parse_args()
    programs = {'central': central}
    for index in range(args.peripherals):
        programs[f'peripheral-{index}'] = peripheral
    runtime.run(programs, args)


if __name__ == '__main__':
    main()
