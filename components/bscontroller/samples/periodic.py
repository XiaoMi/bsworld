# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Keep two periodic advertising synchronizations on one observer."""

import asyncio
from functools import partial

from bumble import data_types
from bumble.core import AdvertisingData
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    AdvertisingType,
    Device,
    PeriodicAdvertisingParameters,
)
from bumble.hci import OwnAddressType, Phy

from . import runtime

SIDS = {'periodic-a': 1, 'periodic-b': 2}
LOCAL_NAME = AdvertisingData.Type.COMPLETE_LOCAL_NAME


async def scan(device):
    await device.start_scanning(
        active=False,
        own_address_type=OwnAddressType.PUBLIC,
        scan_interval=60,
        scan_window=30,
        scanning_phys=[Phy.LE_1M],
    )


async def advertise(device, addresses, sid):
    """Send a periodic train with ``sid`` until the observer advertises, which
    it does once it has received from both trains. Then end the train."""
    observer_done = asyncio.Event()

    def on_advertisement(advertisement):
        if advertisement.address == addresses['observer']:
            observer_done.set()

    device.on(Device.EVENT_ADVERTISEMENT, on_advertisement)
    data = bytes(AdvertisingData([data_types.CompleteLocalName(device.name)]))
    interval = 80 + sid * 20
    advertiser = await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=False
            ),
            own_address_type=OwnAddressType.PUBLIC,
            advertising_sid=sid,
            primary_advertising_interval_min=40,
            primary_advertising_interval_max=60,
        ),
        advertising_data=data,
        periodic_advertising_parameters=PeriodicAdvertisingParameters(
            interval, interval
        ),
        periodic_advertising_data=data,
    )
    await advertiser.start_periodic()
    await scan(device)
    try:
        await observer_done.wait()
    finally:
        await device.stop_scanning()
    await advertiser.stop_periodic()
    await advertiser.stop()
    await advertiser.remove()


async def observer(device, addresses):
    """Synchronize with both periodic trains and receive fresh data from each
    while both synchronizations are active.

    Then advertise to tell the periodic advertisers, and stop advertising once
    both synchronizations are lost because the trains have ended.
    """
    advertisements = asyncio.Queue()
    device.on(Device.EVENT_ADVERTISEMENT, advertisements.put_nowait)
    await scan(device)
    unseen = set(SIDS)
    while unseen:
        report = await advertisements.get()
        unseen.discard(report.data.get(LOCAL_NAME))
    device.remove_listener(Device.EVENT_ADVERTISEMENT, advertisements.put_nowait)

    reports = {}
    received = {}
    trains_ended = []  # One event per sync, set when the sync is lost.
    for name, sid in SIDS.items():
        # The Controller reports the sync lost 1 s after its train ends.
        sync = await device.create_periodic_advertising_sync(
            addresses[name], sid, sync_timeout=1
        )
        trains_ended.append(asyncio.Event())
        sync.once(sync.EVENT_LOSS, trains_ended[-1].set)
        queue = asyncio.Queue()
        sync.on(sync.EVENT_PERIODIC_ADVERTISEMENT, queue.put_nowait)
        report = await queue.get()
        assert report.data.get(LOCAL_NAME) == name
        reports[name] = queue
        received[name] = 1

    # Check for fresh data from both trains with both syncs active.
    for queue in reports.values():
        while not queue.empty():
            queue.get_nowait()
    for name, queue in reports.items():
        report = await queue.get()
        assert report.data.get(LOCAL_NAME) == name
        received[name] += 1
    await device.stop_scanning()

    await device.start_advertising(
        AdvertisingType.UNDIRECTED,
        own_address_type=OwnAddressType.PUBLIC,
        advertising_data=bytes(
            AdvertisingData([data_types.CompleteLocalName(device.name)])
        ),
        advertising_interval_min=40,
        advertising_interval_max=60,
    )
    try:
        for ended in trains_ended:
            await ended.wait()
    finally:
        await device.stop_advertising()
    return {'syncs': len(received), 'periodic_reports': received}


def main():
    runtime.main(
        {
            **{name: partial(advertise, sid=sid) for name, sid in SIDS.items()},
            'observer': observer,
        },
        __doc__,
    )


if __name__ == '__main__':
    main()
