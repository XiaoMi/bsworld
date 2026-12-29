# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read remote LE transmit power and observe a path loss zone."""

import asyncio
import struct

from bumble import hci
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    Connection,
    Device,
)

from . import runtime

LE_1M = 1
REMOTE_POWER_READ = 2
MIDDLE_ZONE = 1


async def peripheral(device, addresses):
    """Advertise until the Central connects. Remove the advertising set once the
    Central disconnects."""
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


async def read_remote_tx_power(device, handle):
    # Bumble dispatches these LE events by name and leaves their payloads as bytes.
    reports = asyncio.Queue()
    device.host.on_hci_le_transmit_power_reporting_event = reports.put_nowait
    await device.send_async_command(
        hci.HCI_Command(
            op_code=hci.HCI_LE_READ_REMOTE_TRANSMIT_POWER_LEVEL_COMMAND,
            parameters=struct.pack('<HB', handle, LE_1M),
        )
    )
    event = await reports.get()
    status, reported_handle, reason, phy, tx_power, _, _ = struct.unpack(
        '<BHBBbBb', event.parameters[1:]
    )
    assert (status, reported_handle, reason, phy) == (
        hci.HCI_ErrorCode.SUCCESS,
        handle,
        REMOTE_POWER_READ,
        LE_1M,
    )
    assert -127 <= tx_power <= 20
    return tx_power


async def read_path_loss(device, handle):
    """Enable path loss reporting and return the first reported path loss."""
    reports = asyncio.Queue()
    device.host.on_hci_le_path_loss_threshold_event = reports.put_nowait
    # Use 70 dB and 20 dB thresholds, 2 dB hysteresis and three connection events.
    await device.send_sync_command(
        hci.HCI_Command(
            op_code=hci.HCI_LE_SET_PATH_LOSS_REPORTING_PARAMETERS_COMMAND,
            parameters=struct.pack('<HBBBBH', handle, 70, 2, 20, 2, 3),
        )
    )
    await device.send_sync_command(
        hci.HCI_Command(
            op_code=hci.HCI_LE_SET_PATH_LOSS_REPORTING_ENABLE_COMMAND,
            parameters=struct.pack('<HB', handle, 1),
        )
    )
    event = await reports.get()
    reported_handle, path_loss, zone = struct.unpack('<HBB', event.parameters[1:])
    assert (reported_handle, zone) == (handle, MIDDLE_ZONE)
    assert 20 < path_loss < 70
    return path_loss


async def central(device, addresses):
    """Read the Peripheral's transmit power, then wait for the first path loss
    zone report on the link."""
    connection = await device.connect(
        addresses['peripheral'], own_address_type=hci.OwnAddressType.PUBLIC
    )
    try:
        tx_power = await read_remote_tx_power(device, connection.handle)
        path_loss = await read_path_loss(device, connection.handle)
    finally:
        await connection.disconnect()
    return {
        'remote_tx_power_dbm': tx_power,
        'path_loss_db': path_loss,
        'zone': 'middle',
    }


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
