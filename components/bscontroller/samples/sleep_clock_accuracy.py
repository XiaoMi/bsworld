# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read the peer's sleep clock accuracy before and after it improves."""

import asyncio
import struct

from bumble import hci
from bumble.core import UUID
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    Connection,
    Device,
    Peer,
)
from bumble.gatt import Characteristic, CharacteristicValue, Service

from . import runtime

CLOCK_SERVICE = UUID('FD73E426-EABB-44AB-92AF-3FA469F174CB', 'Sleep Clock')
IMPROVE_REQUEST = UUID('FD73E427-EABB-44AB-92AF-3FA469F174CB', 'Improve Request')


async def peripheral(device, addresses):
    """Improve the local sleep clock accuracy when the Central writes the
    Improve Request characteristic. Remove the advertising set once the Central
    disconnects."""

    async def improve_sca(connection, value):
        # Answer the write once the Controller accepts the change. It applies
        # the change at its next connection event, before the Central can send
        # another SCA request.
        await device.send_sync_command(
            hci.HCI_Command(
                op_code=hci.HCI_LE_MODIFY_SLEEP_CLOCK_ACCURACY_COMMAND,
                parameters=b'\x00',  # Improve the local sleep clock accuracy.
            )
        )

    device.add_service(
        Service(
            CLOCK_SERVICE,
            [
                Characteristic(
                    IMPROVE_REQUEST,
                    Characteristic.Properties.WRITE,
                    Characteristic.WRITEABLE,
                    CharacteristicValue(write=improve_sca),
                )
            ],
        )
    )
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


async def read_peer_sca(device, handle):
    # Bumble dispatches this LE event by name and leaves its payload as bytes.
    reports = asyncio.Queue()
    device.host.on_hci_le_request_peer_sca_complete_event = reports.put_nowait
    await device.send_async_command(
        hci.HCI_Command(
            op_code=hci.HCI_LE_REQUEST_PEER_SCA_COMMAND,
            parameters=struct.pack('<H', handle),
        )
    )
    event = await reports.get()
    status, reported_handle, sca = struct.unpack('<BHB', event.parameters[1:])
    assert (status, reported_handle) == (hci.HCI_ErrorCode.SUCCESS, handle)
    return sca


async def central(device, addresses):
    """Read the Peripheral's SCA, write its Improve Request characteristic, and
    read the SCA again."""
    connection = await device.connect(
        addresses['peripheral'], own_address_type=hci.OwnAddressType.PUBLIC
    )
    try:
        [service] = await Peer(connection).discover_service(CLOCK_SERVICE)
        [request] = await service.discover_characteristics([IMPROVE_REQUEST])
        before = await read_peer_sca(device, connection.handle)
        await request.write_value(b'\x01', with_response=True)
        after = await read_peer_sca(device, connection.handle)
    finally:
        await connection.disconnect()
    assert (before, after) == (5, 7)  # From 31–50 ppm to 0–20 ppm.
    return {'peer_sca_before': before, 'peer_sca_after': after}


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
