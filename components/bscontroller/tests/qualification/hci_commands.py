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
    HCI_LE_PERIODIC_SYNC_TIMEOUT_MIN,
)
from bscontroller.radio.base import Phy
from tests.qualification.packets import PEER_ADDRESS
from tests.support import LE_EVENT_MASK_V1

AdvType = hci.HCI_LE_Set_Advertising_Parameters_Command.AdvertisingType

TX_POWER_NO_PREFERENCE = (
    hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.TX_POWER_NO_PREFERENCE
)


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


def extended_parameters(*, coding_options=None, **changes):
    values = {
        'advertising_handle': 0,
        'advertising_event_properties': 0,
        'primary_advertising_interval_min': HCI_LE_ADV_INTERVAL_MIN,
        'primary_advertising_interval_max': HCI_LE_ADV_INTERVAL_MIN,
        'primary_advertising_channel_map': 1,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'peer_address_type': hci.AddressType.PUBLIC_DEVICE,
        'peer_address': hci.Address.ANY,
        'advertising_filter_policy': 0,
        'advertising_tx_power': TX_POWER_NO_PREFERENCE,
        'primary_advertising_phy': Phy.LE_1M,
        'secondary_advertising_max_skip': 0,
        'secondary_advertising_phy': Phy.LE_1M,
        'advertising_sid': 3,
        'scan_request_notification_enable': 0,
    }
    if coding_options is None:
        return hci.HCI_LE_Set_Extended_Advertising_Parameters_Command(
            **(values | changes)
        )
    return hci.HCI_LE_Set_Extended_Advertising_Parameters_V2_Command(
        **(values | changes),
        primary_advertising_phy_options=coding_options[0],
        secondary_advertising_phy_options=coding_options[1],
    )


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


def create_connection(*, extended=False, **changes):
    values = {
        'initiator_filter_policy': 0,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'peer_address_type': hci.AddressType.RANDOM_DEVICE,
        'peer_address': PEER_ADDRESS,
    }
    if extended:
        values |= {
            'initiating_phys': hci.PhyBit.LE_1M,
            'scan_intervals': [48],
            'scan_windows': [48],
            'connection_interval_mins': [24],
            'connection_interval_maxs': [24],
            'max_latencies': [0],
            'supervision_timeouts': [100],
            'min_ce_lengths': [0],
            'max_ce_lengths': [0],
        }
        return hci.HCI_LE_Extended_Create_Connection_Command(**(values | changes))
    values |= {
        'le_scan_interval': 48,
        'le_scan_window': 48,
        'connection_interval_min': 24,
        'connection_interval_max': 24,
        'max_latency': 0,
        'supervision_timeout': 100,
        'min_ce_length': 0,
        'max_ce_length': 0,
    }
    return hci.HCI_LE_Create_Connection_Command(**(values | changes))


def create_sync(**changes):
    values = {
        'options': 0,
        'advertising_sid': 3,
        'advertiser_address_type': hci.AddressType.RANDOM_DEVICE,
        'advertiser_address': PEER_ADDRESS,
        'skip': 0,
        'sync_timeout': HCI_LE_PERIODIC_SYNC_TIMEOUT_MIN,
        'sync_cte_type': 0,
    }
    return hci.HCI_LE_Periodic_Advertising_Create_Sync_Command(**(values | changes))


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
