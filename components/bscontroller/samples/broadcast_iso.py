# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Broadcast two ISO streams to independent Bumble synchronized receivers."""

import asyncio
from functools import partial

from bumble import data_types
from bumble.core import AdvertisingData
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    AdvertisingType,
    BigParameters,
    BigSyncParameters,
    Device,
    PeriodicAdvertisingParameters,
)
from bumble.hci import OwnAddressType, Phy

from . import runtime

SDU_INTERVAL_US = 20_000
SDU_COUNT = 20
STREAMS = [
    [bytes([bis, sequence]) + bytes(range(62)) for sequence in range(SDU_COUNT)]
    for bis in (1, 2)
]


async def scan(device):
    await device.start_scanning(
        active=False,
        own_address_type=OwnAddressType.PUBLIC,
        scan_interval=60,
        scan_window=30,
        scanning_phys=[Phy.LE_1M],
    )


async def broadcast(device, addresses, *, phy, framed, code):
    """Create a BIG and wait until every other device advertises, which a
    receiver does once it has synchronized to the BIG. Then send ``STREAMS``
    and end the BIG once the Controller has sent every SDU; the receivers need
    nothing more from it."""
    receivers = {address for name, address in addresses.items() if name != device.name}
    advertiser = await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=False
            ),
            own_address_type=OwnAddressType.PUBLIC,
            advertising_sid=1,
            primary_advertising_interval_min=40,
            primary_advertising_interval_max=60,
        ),
        periodic_advertising_parameters=PeriodicAdvertisingParameters(80, 80),
    )
    await advertiser.start_periodic()
    big = await device.create_big(
        advertiser,
        BigParameters(
            num_bis=2,
            sdu_interval=SDU_INTERVAL_US,
            max_sdu=64,
            max_transport_latency=80,
            rtn=1,
            phy=1 << (phy - 1),
            framing=BigParameters.Framing.FRAMED
            if framed
            else BigParameters.Framing.UNFRAMED,
            broadcast_code=code,
        ),
    )
    for link in big.bis_links:
        await link.setup_data_path(link.Direction.HOST_TO_CONTROLLER)

    unsynchronized = set(receivers)
    synchronized = asyncio.Event()

    def on_advertisement(advertisement):
        unsynchronized.discard(advertisement.address)
        if not unsynchronized:
            synchronized.set()

    device.on(Device.EVENT_ADVERTISEMENT, on_advertisement)
    await scan(device)
    try:
        await synchronized.wait()
    finally:
        await device.stop_scanning()

    for frame in zip(*STREAMS, strict=True):
        for link, payload in zip(big.bis_links, frame, strict=True):
            link.write(payload)
        # Pace the SDUs at the SDU interval, as an audio source would.
        await asyncio.sleep(SDU_INTERVAL_US / 1_000_000)
    for link in big.bis_links:
        await link.drain()
    await big.terminate()
    await advertiser.stop_periodic()
    await advertiser.stop()
    await advertiser.remove()
    return {
        'bis': len(big.bis_links),
        'receivers': len(receivers),
        'encrypted': code is not None,
        'framed': framed,
        'phy': phy,
    }


async def receive(device, addresses, *, code):
    """Synchronize to the broadcaster's BIG, advertise until its first SDU
    arrives, and check that the BIG carries ``STREAMS``."""
    await scan(device)
    sync = await device.create_periodic_advertising_sync(
        addresses['broadcaster'], sid=1, sync_timeout=5
    )
    if sync.state != sync.State.ESTABLISHED:
        established = asyncio.Event()
        sync.once(sync.EVENT_ESTABLISHMENT, established.set)
        await established.wait()
    await device.stop_scanning()
    big_sync = await device.create_big_sync(
        sync,
        BigSyncParameters(big_sync_timeout=100, bis=[1, 2], broadcast_code=code),
    )
    queues = []
    for link in big_sync.bis_links:
        queue = asyncio.Queue()
        link.sink = queue.put_nowait
        await link.setup_data_path(link.Direction.CONTROLLER_TO_HOST)
        queues.append(queue)

    await device.start_advertising(
        AdvertisingType.UNDIRECTED,
        own_address_type=OwnAddressType.PUBLIC,
        advertising_data=bytes(
            AdvertisingData([data_types.CompleteLocalName(device.name)])
        ),
        advertising_interval_min=40,
        advertising_interval_max=60,
    )
    for queue, stream in zip(queues, STREAMS, strict=True):
        for expected in stream:
            packet = await queue.get()
            # An unused transmission slot can yield an empty report.
            while not packet.iso_sdu_fragment:
                packet = await queue.get()
            if device.is_advertising:
                # The broadcaster sends only after every receiver advertised.
                await device.stop_advertising()
            assert packet.pb_flag == 2 and packet.packet_status_flag == 0
            assert packet.iso_sdu_fragment == expected
    await big_sync.terminate()
    await sync.terminate()
    return {'bis': len(big_sync.bis_links), 'sdus_per_stream': SDU_COUNT}


def main():
    parser = runtime.argument_parser(__doc__)
    parser.add_argument('--encrypted', action='store_true')
    parser.add_argument('--framed', action='store_true')
    parser.add_argument(
        '--phy',
        type=int,
        choices=(1, 2, 3),
        default=2,
        help='1=LE 1M, 2=LE 2M, 3=LE Coded',
    )
    parser.add_argument('--receivers', type=runtime.positive_int, default=2)
    args = parser.parse_args()
    code = b'broadcast-sample' if args.encrypted else None
    programs = {
        'broadcaster': partial(broadcast, phy=args.phy, framed=args.framed, code=code)
    }
    for n in range(args.receivers):
        programs[f'receiver-{n}'] = partial(receive, code=code)
    runtime.run(programs, args)


if __name__ == '__main__':
    main()
