# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Bumble broadcaster and observer over two BSControllers."""

import asyncio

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


async def advertiser(device, addresses):
    """Broadcast the device name in ``ADVERTISING_EVENTS`` non-connectable
    advertising events. Return when the Controller ends the advertising set
    after the last event."""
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
    await advertising_set.start(max_advertising_events=ADVERTISING_EVENTS)
    status = await terminated
    await advertising_set.remove()
    assert status == hci.HCI_ErrorCode.LIMIT_REACHED_ERROR


async def observer(device, addresses):
    """Scan passively until an advertisement from the advertiser carries its
    name."""
    found = asyncio.Event()

    def on_advertisement(advertisement):
        if (
            advertisement.address == addresses['advertiser']
            and advertisement.data.get(AdvertisingData.Type.COMPLETE_LOCAL_NAME)
            == 'advertiser'
        ):
            found.set()

    device.on(Device.EVENT_ADVERTISEMENT, on_advertisement)
    await device.start_scanning(
        active=False,
        own_address_type=hci.OwnAddressType.PUBLIC,
        scan_interval=60,
        scan_window=30,
        scanning_phys=[hci.Phy.LE_1M],
    )
    try:
        await found.wait()
    finally:
        await device.stop_scanning()
    return {'advertisements': {'advertiser': 1}}


def main():
    runtime.main({'advertiser': advertiser, 'observer': observer}, __doc__)


if __name__ == '__main__':
    main()
