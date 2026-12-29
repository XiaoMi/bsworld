# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reduce an LE connection interval to 5 ms and use GATT on the new schedule."""

import asyncio
import struct

from bumble import hci
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    Connection,
    Device,
    Peer,
)

from . import runtime


async def enable_short_intervals(device):
    # LE Set Host Feature v2 carries a two-octet bit number.
    response = await device.send_sync_command_raw(
        hci.HCI_Command(
            op_code=hci.HCI_LE_SET_HOST_FEATURE_V2_COMMAND,
            parameters=struct.pack(
                '<HB', hci.LeFeature.SHORTER_CONNECTION_INTERVALS_HOST_SUPPORT, 1
            ),
        )
    )
    assert bytes(response)[6] == hci.HCI_ErrorCode.SUCCESS
    await device.send_sync_command(
        hci.HCI_LE_Set_Default_Rate_Parameters_Command(
            connection_interval_min=10,
            connection_interval_max=240,
            subrate_min=1,
            subrate_max=1,
            max_latency=0,
            continuation_number=0,
            supervision_timeout=400,
            min_ce_length=1,
            max_ce_length=240,
        )
    )


async def peripheral(device, addresses):
    """Advertise connectably. When the Central disconnects, check and return the
    connection interval this side ended with."""
    await enable_short_intervals(device)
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
    interval = connection.parameters.connection_interval
    assert interval == 5, f'Peripheral interval is {interval} ms'
    return {'connection_interval_ms': interval}


async def central(device, addresses):
    """Connect, request a 5 ms connection interval and discover services before and
    after the update."""
    await enable_short_intervals(device)
    connection = await device.connect(
        addresses['peripheral'], own_address_type=hci.OwnAddressType.PUBLIC
    )
    try:
        before = connection.parameters.connection_interval
        # Exchange an ATT request so the ACL is established before requesting a rate.
        peer = Peer(connection)
        assert await peer.discover_services()
        await connection.update_parameters_with_subrate(
            connection_interval_min=5,
            connection_interval_max=5,
            subrate_min=1,
            subrate_max=1,
            max_latency=0,
            continuation_number=0,
            supervision_timeout=4_000,
            min_ce_length=0.125,
            max_ce_length=5,
        )
        assert await peer.discover_services()
        after = connection.parameters.connection_interval
    finally:
        await connection.disconnect()
    assert after == 5
    return {'before_ms': before, 'after_ms': after}


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
