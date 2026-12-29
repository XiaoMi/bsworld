# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Change the LE 1M inter-frame space from Central to Peripheral."""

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


async def peripheral(device, addresses):
    """Advertise until the Central connects. Remove the advertising set once the
    Central disconnects."""
    # The Peripheral also reports the update; only the Central checks it.
    device.host.on_hci_le_frame_space_update_complete_event = lambda event: None
    connected = asyncio.get_running_loop().create_future()
    device.once(Device.EVENT_CONNECTION, connected.set_result)
    advertiser = await device.create_advertising_set(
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
    await advertiser.remove()


async def update_frame_space(device, handle):
    update = hci.HCI_LE_Frame_Space_Update_Command
    direction = update.SpacingType.T_IFS_ACL_CP
    completion = asyncio.Queue()
    # Bumble dispatches this LE event by name with raw HCI parameters.
    device.host.on_hci_le_frame_space_update_complete_event = completion.put_nowait
    await device.send_async_command(
        update(handle, 200, 200, hci.PhyBit.LE_1M, direction)
    )
    event = await completion.get()
    status, reported_handle, _, spacing, phy, types = struct.unpack(
        '<BHBHBH', event.parameters[1:]
    )
    assert (status, reported_handle, spacing, phy, types) == (
        hci.HCI_ErrorCode.SUCCESS,
        handle,
        200,
        hci.PhyBit.LE_1M,
        direction,
    )
    return spacing


async def central(device, addresses):
    """Set a 200 µs LE 1M frame space from Central to Peripheral, then discover
    the Peripheral's services over the updated link."""
    connection = await device.connect(
        addresses['peripheral'], own_address_type=hci.OwnAddressType.PUBLIC
    )
    try:
        spacing = await update_frame_space(device, connection.handle)
        services = await Peer(connection).discover_services()
    finally:
        await connection.disconnect()
    assert services
    return {'central_to_peripheral_us': spacing, 'services_discovered': len(services)}


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
