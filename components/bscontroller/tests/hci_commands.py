# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""HCI command builders shared by unit tests and qualification scripts."""

from bscontroller import hci
from bscontroller.hci import HCI_LE_ADV_INTERVAL_MIN, HCI_LE_PERIODIC_SYNC_TIMEOUT_MIN
from bscontroller.radio.base import Phy

PEER_ADDRESS = hci.Address('C0:11:22:33:44:55', hci.AddressType.RANDOM_DEVICE)
TX_POWER_NO_PREFERENCE = (
    hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.TX_POWER_NO_PREFERENCE
)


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
