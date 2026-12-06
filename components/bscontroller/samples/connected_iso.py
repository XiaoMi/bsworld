# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exchange ISO data in both directions over one Connected Isochronous Stream."""

import asyncio

from bumble import hci
from bumble.device import (
    AdvertisingEventProperties,
    AdvertisingParameters,
    CigParameters,
    CisLink,
    Connection,
    ConnectionParametersPreferences,
    Device,
)

from . import runtime

CIG = CigParameters(
    cig_id=1,
    sdu_interval_c_to_p=20_000,
    sdu_interval_p_to_c=20_000,
    max_transport_latency_c_to_p=50,
    max_transport_latency_p_to_c=50,
    cis_parameters=[
        CigParameters.CisParameters(
            cis_id=1,
            max_sdu_c_to_p=32,
            max_sdu_p_to_c=32,
            phy_c_to_p=hci.PhyBit.LE_1M,
            phy_p_to_c=hci.PhyBit.LE_1M,
            rtn_c_to_p=1,
            rtn_p_to_c=1,
        )
    ],
)
CENTRAL_SDU = b'Hello from Central'
PERIPHERAL_SDU = b'Hello from Peripheral'


async def enable_cis(device):
    await device.send_sync_command(
        hci.HCI_LE_Set_Host_Feature_Command(
            bit_number=hci.LeFeature.CONNECTED_ISOCHRONOUS_STREAM, bit_value=1
        )
    )


async def exchange(cis, sdu, expected):
    """Send ``sdu`` over ``cis`` and check that the peer sent ``expected``."""
    inbox = asyncio.Queue()
    cis.sink = inbox.put_nowait
    await cis.setup_data_path(CisLink.Direction.CONTROLLER_TO_HOST)
    await cis.setup_data_path(CisLink.Direction.HOST_TO_CONTROLLER)
    cis.write(sdu)
    packet = await inbox.get()
    # Idle ISO events may appear before the first nonempty SDU.
    while not packet.iso_sdu_fragment:
        packet = await inbox.get()
    assert packet.packet_status_flag == 0
    assert packet.iso_sdu_fragment == expected


async def peripheral(device, addresses):
    """Advertise, accept the Central's CIS and exchange SDUs over it. Return when
    the Central disconnects."""
    await enable_cis(device)
    loop = asyncio.get_running_loop()
    connected = loop.create_future()
    device.once(Device.EVENT_CONNECTION, connected.set_result)
    request = loop.create_future()
    device.once(Device.EVENT_CIS_REQUEST, request.set_result)
    await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=True
            ),
            own_address_type=hci.OwnAddressType.PUBLIC,
        )
    )
    acl = await connected
    disconnected = asyncio.Event()
    acl.once(Connection.EVENT_DISCONNECTION, lambda _: disconnected.set())
    cis = await request
    await device.accept_cis_request(cis)
    await exchange(cis, PERIPHERAL_SDU, CENTRAL_SDU)
    await disconnected.wait()
    return {'sdus_received': 1}


async def central(device, addresses):
    """Connect, create a CIS and exchange SDUs; return the ISO interval."""
    await enable_cis(device)
    acl = await device.connect(
        addresses['peripheral'],
        own_address_type=hci.OwnAddressType.PUBLIC,
        connection_parameters_preferences={
            hci.Phy.LE_1M: ConnectionParametersPreferences(40, 40)
        },
    )
    try:
        (handle,) = await device.setup_cig(CIG)
        (cis,) = await device.create_cis([(handle, acl)])
        await exchange(cis, CENTRAL_SDU, PERIPHERAL_SDU)
        await cis.disconnect()
        await device.send_sync_command(hci.HCI_LE_Remove_CIG_Command(CIG.cig_id))
    finally:
        await acl.disconnect()
    return {'cis': 1, 'iso_interval_ms': cis.iso_interval, 'sdus_received': 1}


def main():
    runtime.main({'central': central, 'peripheral': peripheral}, __doc__)


if __name__ == '__main__':
    main()
