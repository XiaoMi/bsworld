# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Advertise with S=2 on the primary PHY and S=8 on the secondary PHY."""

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
DATA = bytes(AdvertisingData([data_types.CompleteLocalName('coded advertiser')]))


async def support_coding_selection(device):
    await device.send_sync_command(
        hci.HCI_LE_Set_Host_Feature_Command(
            bit_number=hci.LeFeature.ADVERTISING_CODING_SELECTION_HOST_SUPPORT,
            bit_value=1,
        )
    )


async def advertiser(device, addresses):
    """Advertise ``DATA`` on the LE Coded PHY in ``ADVERTISING_EVENTS``
    extended advertising events. Return when the Controller ends the
    advertising set after the last event."""
    await support_coding_selection(device)
    advertising_set = await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=False
            ),
            primary_advertising_interval_min=80,
            primary_advertising_interval_max=80,
            own_address_type=hci.OwnAddressType.PUBLIC,
            primary_advertising_phy=hci.Phy.LE_CODED,
            secondary_advertising_phy=hci.Phy.LE_CODED,
        ),
        advertising_data=DATA,
        auto_start=False,
    )
    # Bumble configures the set with version 1 of the parameters command, which
    # cannot require a coding. Version 2 appends the primary and secondary PHY
    # options to the same parameters.
    parameters_v1 = hci.HCI_LE_Set_Extended_Advertising_Parameters_Command(
        advertising_handle=advertising_set.advertising_handle,
        advertising_event_properties=0,
        primary_advertising_interval_min=128,
        primary_advertising_interval_max=128,
        primary_advertising_channel_map=0x07,
        own_address_type=hci.OwnAddressType.PUBLIC,
        peer_address_type=0,
        peer_address=hci.Address.ANY,
        advertising_filter_policy=0,
        advertising_tx_power=0x7F,
        primary_advertising_phy=hci.Phy.LE_CODED,
        secondary_advertising_max_skip=0,
        secondary_advertising_phy=hci.Phy.LE_CODED,
        advertising_sid=0,
        scan_request_notification_enable=0,
    )
    response = await device.send_sync_command_raw(
        hci.HCI_Command(
            op_code=hci.HCI_LE_SET_EXTENDED_ADVERTISING_PARAMETERS_V2_COMMAND,
            parameters=parameters_v1.parameters + b'\x03\x04',  # Require S=2, S=8.
        )
    )
    assert response.parameters[3] == hci.HCI_ErrorCode.SUCCESS

    terminated = asyncio.get_running_loop().create_future()
    advertising_set.once(AdvertisingSet.EVENT_TERMINATION, terminated.set_result)
    await advertising_set.start(max_advertising_events=ADVERTISING_EVENTS)
    status = await terminated
    await advertising_set.remove()
    assert status == hci.HCI_ErrorCode.LIMIT_REACHED_ERROR


async def scanner(device, addresses):
    """Scan the LE Coded PHY until ``DATA`` arrives from the advertiser and check
    the coding of its primary and secondary PHYs."""
    await support_coding_selection(device)
    received = asyncio.get_running_loop().create_future()

    def on_advertisement(advertisement):
        if (
            advertisement.address == addresses['advertiser']
            and advertisement.data_bytes == DATA
            and not received.done()
        ):
            received.set_result(
                (advertisement.primary_phy, advertisement.secondary_phy)
            )

    device.on(Device.EVENT_ADVERTISEMENT, on_advertisement)
    await device.start_scanning(
        active=False,
        own_address_type=hci.OwnAddressType.PUBLIC,
        scan_interval=10,
        scan_window=10,
        scanning_phys=[hci.Phy.LE_CODED],
    )
    try:
        phys = await received
    finally:
        await device.stop_scanning()
    # The extended advertising report uses 0x04 for S=2 and 0x03 for S=8.
    assert phys == (0x04, 0x03)
    return {'primary_coding': 2, 'secondary_coding': 8}


def main():
    runtime.main({'advertiser': advertiser, 'scanner': scanner}, __doc__)


if __name__ == '__main__':
    main()
