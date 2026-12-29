# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Expire an ACL packet before transmission and deliver the next ATT write."""

import asyncio
import struct

from bumble import hci
from bumble.att import ATT_CID, ATT_Write_Command
from bumble.core import UUID
from bumble.device import Connection, ConnectionParametersPreferences, Device, Peer
from bumble.gatt import Characteristic, Service
from bumble.l2cap import L2CAP_PDU

from . import runtime

SERVICE_UUID = UUID('7ACED21C-0212-43B5-90DF-3FE3C195E0DB')
ATTRIBUTE_UUID = UUID('8B598A1C-805A-4D38-8E21-797F756F1C86')


def enqueue_write(queue, handle, attribute_handle, value, *, flushable=False):
    """Build the ATT write directly to select its HCI packet boundary flag."""
    att = ATT_Write_Command(attribute_handle=attribute_handle, attribute_value=value)
    pdu = bytes(L2CAP_PDU(ATT_CID, bytes(att)))
    boundary = (
        hci.HCI_ACL_PB_FIRST_FLUSHABLE
        if flushable
        else hci.HCI_ACL_PB_FIRST_NON_FLUSHABLE
    )
    queue.enqueue(hci.HCI_AclDataPacket(handle, boundary, 0, len(pdu), pdu), handle)


async def peripheral(device, addresses):
    """Serve a writable attribute. When the Central disconnects, check that only
    the writes before and after the expired one arrived, and return them."""
    attribute = Characteristic(
        ATTRIBUTE_UUID,
        Characteristic.Properties.WRITE_WITHOUT_RESPONSE,
        Characteristic.Permissions.WRITEABLE,
    )
    device.add_service(Service(SERVICE_UUID, [attribute]))
    writes = []
    attribute.on(attribute.EVENT_WRITE, lambda _, value: writes.append(value))
    connected = asyncio.get_running_loop().create_future()
    device.once(Device.EVENT_CONNECTION, connected.set_result)
    await device.start_advertising(own_address_type=hci.OwnAddressType.PUBLIC)
    connection = await connected
    disconnected = asyncio.Event()
    connection.once(Connection.EVENT_DISCONNECTION, lambda _: disconnected.set())
    await disconnected.wait()
    assert writes == [b'anchor', b'keep'], writes
    return {'writes': [value.decode() for value in writes]}


async def central(device, addresses):
    """Find the Peripheral's attribute, then send an anchor write, a flushable
    write that expires and one more. Check that the last two both return their
    HCI credits."""
    connection = await device.connect(
        addresses['peripheral'],
        own_address_type=hci.OwnAddressType.PUBLIC,
        connection_parameters_preferences={
            hci.Phy.LE_1M: ConnectionParametersPreferences(
                connection_interval_min=40, connection_interval_max=40
            )
        },
    )
    try:
        peer = Peer(connection)
        (service,) = await peer.discover_service(SERVICE_UUID)
        (attribute,) = await peer.discover_characteristics([ATTRIBUTE_UUID], service)
        handle = connection.handle
        response = await device.send_sync_command_raw(
            hci.HCI_Command(
                op_code=hci.HCI_WRITE_AUTOMATIC_FLUSH_TIMEOUT_COMMAND,
                parameters=struct.pack('<HH', handle, 2),  # 2 × 0.625 ms.
            )
        )
        assert response.parameters[3] == hci.HCI_ErrorCode.SUCCESS
        queue = device.host.get_data_packet_queue(handle)
        assert queue is not None

        enqueue_write(queue, handle, attribute.handle, b'anchor')
        await queue.drain(handle)

        # Send between connection events so the 1.25 ms timeout can elapse.
        interval_s = connection.parameters.connection_interval / 1000
        await asyncio.sleep(interval_s / 4)
        completed = queue.completed
        enqueue_write(queue, handle, attribute.handle, b'expire', flushable=True)
        enqueue_write(queue, handle, attribute.handle, b'keep')
        await queue.drain(handle)
        credits = queue.completed - completed
    finally:
        await connection.disconnect()
    assert credits == 2
    return {'credits_returned': credits}


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
