# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Three devices advertise and scan simultaneously."""

import asyncio
from collections import Counter

from bumble import data_types, hci
from bumble.core import AdvertisingData
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    AdvertisingSet,
    Device,
)

from . import runtime

ADVERTISING_EVENTS = 20


async def advertise_and_scan(device, addresses):
    """Advertise the device name in ``ADVERTISING_EVENTS`` non-connectable
    events while scanning for the other devices.

    Return the number of advertisements received from each other device once
    the Controller has ended this device's advertising set after its last event
    and every other device has been heard.
    """
    peers = {
        name: address for name, address in addresses.items() if name != device.name
    }
    seen = Counter()
    heard_every_peer = asyncio.Event()

    def on_advertisement(advertisement):
        name = advertisement.data.get(AdvertisingData.Type.COMPLETE_LOCAL_NAME)
        if name in peers and advertisement.address == peers[name]:
            seen[name] += 1
            if len(seen) == len(peers):
                heard_every_peer.set()

    device.on(Device.EVENT_ADVERTISEMENT, on_advertisement)
    advertising_set = await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=False, is_legacy=True
            ),
            primary_advertising_interval_min=40,
            primary_advertising_interval_max=60,
            own_address_type=hci.OwnAddressType.PUBLIC,
        ),
        advertising_data=bytes(
            AdvertisingData([data_types.CompleteLocalName(device.name)])
        ),
        auto_start=False,
    )
    terminated = asyncio.get_running_loop().create_future()
    advertising_set.once(AdvertisingSet.EVENT_TERMINATION, terminated.set_result)
    await device.start_scanning(
        active=False,
        own_address_type=hci.OwnAddressType.PUBLIC,
        scan_interval=60,
        scan_window=30,
        scanning_phys=[hci.Phy.LE_1M],
    )
    try:
        await advertising_set.start(max_advertising_events=ADVERTISING_EVENTS)
        status = await terminated
        await heard_every_peer.wait()
    finally:
        await device.stop_scanning()
    await advertising_set.remove()
    assert status == hci.HCI_ErrorCode.LIMIT_REACHED_ERROR
    return {'advertisements': dict(seen)}


def main():
    runtime.main(
        {name: advertise_and_scan for name in ('scanner-a', 'scanner-b', 'scanner-c')},
        __doc__,
    )


if __name__ == '__main__':
    main()
