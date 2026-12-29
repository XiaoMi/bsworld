# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""HCI commands with the parameters the tests use by default, and the
command sequences several tests share.

A sequence is Upper Tester steps, ``async def steps(ut, ...)``, that uses
only ``ut.command()``: ``tester.ut.run(steps, ...)`` runs it as one script
at the IUT, and ``steps(tester.ut, ...)`` command by command from the test.
"""

from bscontroller import hci
from bscontroller.hci import (
    HCI_LE_ADV_INTERVAL_MIN,
    HCI_LE_EXT_ADV_DATA_FRAGMENT_SIZE_MAX,
)
from tests.support import LE_EVENT_MASK_V1

AdvType = hci.HCI_LE_Set_Advertising_Parameters_Command.AdvertisingType


def legacy_parameters(**changes):
    values = {
        'advertising_interval_min': HCI_LE_ADV_INTERVAL_MIN,
        'advertising_interval_max': HCI_LE_ADV_INTERVAL_MIN,
        'advertising_type': AdvType.ADV_IND,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'peer_address_type': hci.AddressType.PUBLIC_DEVICE,
        'peer_address': hci.Address.ANY,
        'advertising_channel_map': 1,
        'advertising_filter_policy': 0,
    }
    return hci.HCI_LE_Set_Advertising_Parameters_Command(**(values | changes))


def scan_parameters(*, extended=False, **changes):
    if extended:
        values = {
            'own_address_type': hci.OwnAddressType.PUBLIC,
            'scanning_filter_policy': 0,
            'scanning_phys': hci.PhyBit.LE_1M,
            'scan_types': [0],
            'scan_intervals': [48],
            'scan_windows': [48],
        }
        return hci.HCI_LE_Set_Extended_Scan_Parameters_Command(**(values | changes))
    values = {
        'le_scan_type': 0,
        'le_scan_interval': 48,
        'le_scan_window': 48,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'scanning_filter_policy': 0,
    }
    return hci.HCI_LE_Set_Scan_Parameters_Command(**(values | changes))


def extended_enable(enable=1, handle=0):
    return hci.HCI_LE_Set_Extended_Advertising_Enable_Command(
        enable, [handle], [0], [0]
    )


async def le_features(tester):
    """Return the IUT's LE features page 0 as an integer mask."""
    result = await tester.ut.command(hci.HCI_LE_Read_Local_Supported_Features_Command())
    return int.from_bytes(result.le_features, 'little')


async def set_extended_data(ut, data, *, response=False, preference=0, handle=0):
    """Upper Tester steps: set the extended advertising data, or the scan
    response data, in as many fragments as it needs."""
    command = (
        hci.HCI_LE_Set_Extended_Scan_Response_Data_Command
        if response
        else hci.HCI_LE_Set_Extended_Advertising_Data_Command
    )
    operation = hci.HCI_LE_Set_Extended_Advertising_Data_Command.Operation
    limit = HCI_LE_EXT_ADV_DATA_FRAGMENT_SIZE_MAX
    if len(data) <= limit:
        await ut.command(command(handle, operation.COMPLETE_DATA, preference, data))
        return
    for offset in range(0, len(data), limit):
        fragment = (
            operation.FIRST_FRAGMENT
            if offset == 0
            else (
                operation.LAST_FRAGMENT
                if offset + limit >= len(data)
                else operation.INTERMEDIATE_FRAGMENT
            )
        )
        await ut.command(
            command(handle, fragment, preference, data[offset : offset + limit])
        )


async def set_event_masks(ut, *, general=(1 << 64) - 1, le=LE_EVENT_MASK_V1):
    """Upper Tester steps: set the event mask and the LE event mask."""
    await ut.command(hci.HCI_Set_Event_Mask_Command(general.to_bytes(8, 'little')))
    await ut.command(hci.HCI_LE_Set_Event_Mask_Command(le.to_bytes(8, 'little')))


async def reset_iut(ut):
    """Upper Tester steps: reset the IUT and set the default event masks."""
    await ut.command(hci.HCI_Reset_Command())
    await set_event_masks(ut)
