# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Fragment received ACL data to the Host's packet length, and hold it while
the Host's buffers are full. Once the Controller's own receive buffers are
full too, its Link Layer stops acknowledging data and the peer waits."""

import asyncio
import struct
from collections import Counter

from bumble import hci
from bumble.core import UUID
from bumble.device import Connection, Device, Peer
from bumble.gatt import Characteristic, Service

from . import runtime

SERVICE_UUID = UUID('3B0E2A5C-7A3F-4C55-9C0B-2F7D6A1E4B10')
CHARACTERISTIC_UUID = UUID('3B0E2A5C-7A3F-4C55-9C0B-2F7D6A1E4B11')
VALUE = bytes(range(200))
# One LL PDU each; one more than the Controller's two receive buffers.
NOTIFICATIONS = 3
PACKET_LENGTH = 20
HOST_BUFFERS = 2
HOLD_S = 0.5


class HostBuffers:
    """The Host's ACL buffers. Each received packet takes one; they go back to
    the Controller with Host Number Of Completed Packets at once, unless held."""

    def __init__(self, host):
        self._host = host
        self._receive = host.on_hci_acl_data_packet
        host.on_hci_acl_data_packet = self._on_acl_data
        self.in_use = Counter()
        self.most_in_use = 0
        self.lengths = []
        self.holding = False

    def _on_acl_data(self, packet):
        self.lengths.append(len(packet.data))
        self.in_use[packet.connection_handle] += 1
        self.most_in_use = max(self.most_in_use, self.in_use.total())
        self._receive(packet)
        if not self.holding:
            self.release()

    def release(self):
        """Return every buffer in use. The Controller does not answer."""
        if not self.in_use:
            return
        pairs = b''.join(
            struct.pack('<HH', handle, count) for handle, count in self.in_use.items()
        )
        self._host.send_hci_packet(
            hci.HCI_Command(
                op_code=hci.HCI_HOST_NUMBER_OF_COMPLETED_PACKETS_COMMAND,
                parameters=bytes([len(self.in_use)]) + pairs,
            )
        )
        self.in_use.clear()


async def peripheral(device, addresses):
    """Serve a notifying characteristic; notify the 200-octet value three
    times once the Central subscribes. Check that the Central's Link Layer
    acknowledges them only after the Central's Host returns its buffers."""
    characteristic = Characteristic(
        CHARACTERISTIC_UUID,
        Characteristic.Properties.NOTIFY,
        Characteristic.Permissions.READABLE,
        b'',
    )
    device.add_service(Service(SERVICE_UUID, [characteristic]))
    subscribed = asyncio.Event()
    characteristic.on(Characteristic.EVENT_SUBSCRIPTION, lambda *_: subscribed.set())
    connected = asyncio.get_running_loop().create_future()
    device.once(Device.EVENT_CONNECTION, connected.set_result)
    await device.start_advertising(own_address_type=hci.OwnAddressType.PUBLIC)
    connection = await connected
    disconnected = asyncio.Event()
    connection.once(Connection.EVENT_DISCONNECTION, lambda _: disconnected.set())
    await subscribed.wait()
    loop = asyncio.get_running_loop()
    start = loop.time()
    for _ in range(NOTIFICATIONS):
        await device.notify_subscribers(characteristic, VALUE)
    queue = device.host.get_data_packet_queue(connection.handle)
    await queue.drain(connection.handle)
    acknowledged_s = loop.time() - start
    await disconnected.wait()
    assert acknowledged_s >= HOLD_S, acknowledged_s
    return {
        'notifications': NOTIFICATIONS,
        'acknowledged_after_s': round(acknowledged_s, 6),
    }


async def central(device, addresses):
    """Give the Controller two 20-octet Host buffers and turn flow control on.
    Hold both buffers while subscribing: the notifications wait in the
    Controller and the peer. Then return them and check every value,
    fragmented."""
    host = device.host
    await host.send_command(
        hci.HCI_Host_Buffer_Size_Command(
            host_acl_data_packet_length=PACKET_LENGTH,
            host_synchronous_data_packet_length=0,
            host_total_num_acl_data_packets=HOST_BUFFERS,
            host_total_num_synchronous_data_packets=0,
        ),
        check_result=True,
    )
    await host.send_command(
        hci.HCI_Set_Controller_To_Host_Flow_Control_Command(flow_control_enable=1),
        check_result=True,
    )
    buffers = HostBuffers(host)
    connection = await device.connect(
        addresses['peripheral'], own_address_type=hci.OwnAddressType.PUBLIC
    )
    try:
        peer = Peer(connection)
        await peer.request_mtu(247)
        (service,) = await peer.discover_service(SERVICE_UUID)
        (characteristic,) = await peer.discover_characteristics(
            [CHARACTERISTIC_UUID], service
        )
        values = asyncio.Queue()
        # The responses to the subscription's descriptor discovery and CCCD
        # write take both buffers, so no notification reaches the Host.
        buffers.holding = True
        await peer.subscribe(characteristic, values.put_nowait)
        await asyncio.sleep(HOLD_S)
        held = buffers.in_use.total()
        notified_while_held = values.qsize()
        buffers.holding = False
        buffers.release()
        notified = [await values.get() for _ in range(NOTIFICATIONS)]
    finally:
        await connection.disconnect()
    assert held == HOST_BUFFERS, held
    assert notified_while_held == 0
    assert buffers.most_in_use == HOST_BUFFERS, buffers.most_in_use
    assert max(buffers.lengths) == PACKET_LENGTH, buffers.lengths
    assert notified == [VALUE] * NOTIFICATIONS
    return {
        'host_buffers': HOST_BUFFERS,
        'most_buffers_in_use': buffers.most_in_use,
        'packet_length': PACKET_LENGTH,
        'acl_packets': len(buffers.lengths),
        'notifications': len(notified),
    }


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
