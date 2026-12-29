# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Privacy address selection and HCI/RF boundaries (Core Vol 4, Part E)."""

import pytest

from bscontroller import hci
from tests.hci_commands import extended_parameters
from tests.unit.linklayer.air.advertising import (
    configure_legacy,
    enable_legacy,
    scan_legacy,
)
from tests.unit.linklayer.air.harness import PEER, adv_direct_ind, connect_ind

HOST_RPA = hci.Address('70:81:94:0D:FB:AA')


def test_host_supplied_rpa_is_not_a_controller_generated_local_rpa(iut):
    """A Host-supplied random address is not reported as a local RPA (Vol 4, Part E,
    7.7.65.10).
    """
    iut.ut(hci.HCI_LE_Set_Random_Address_Command(HOST_RPA))
    configure_legacy(iut, own=1)
    enable_legacy(iut)
    iut.lt_tx(connect_ind(advertiser=HOST_RPA), channel=37)
    iut.run(1)
    event = iut.ut_rx(hci.HCI_LE_Enhanced_Connection_Complete_Event)
    assert bytes(event.local_resolvable_private_address) == bytes(6)
    assert event.peer_address == PEER
    assert next(iter(iut.link.connections.values())).self_address == HOST_RPA


def test_random_address_set_after_scan_parameters_applies_on_enable(iut):
    """The random address set before scan enable is the one the scanner uses (Vol 4,
    Part E, 7.8.4).
    """
    iut.ut(hci.HCI_LE_Set_Scan_Parameters_Command(1, 16, 16, 1, 0))
    iut.ut(hci.HCI_LE_Set_Random_Address_Command(HOST_RPA))
    iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(1, 0))
    assert iut.link.scan.address == HOST_RPA
    iut.ut(hci.HCI_LE_Set_Random_Address_Command(PEER), 0x0C)
    assert iut.link.scan.address == HOST_RPA


def test_failed_multi_set_enable_does_not_generate_private_addresses(iut):
    """Verify that LE Set Extended Advertising Enable checks every set before changing
    any advertising or RPA state, so a failure on one set does not generate a local RPA
    for another (Vol 4, Part E, 7.8.56).
    """
    iut.ut(
        hci.HCI_LE_Add_Device_To_Resolving_List_Command(
            1,
            PEER,
            bytes(16),
            bytes(range(16)),
        )
    )
    iut.ut(
        extended_parameters(
            advertising_handle=0,
            own_address_type=2,
            peer_address=PEER,
            peer_address_type=1,
        )
    )
    iut.ut(extended_parameters(advertising_handle=1, own_address_type=1))
    iut.ut(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0, 1], [0, 0], [0, 0]),
        0x12,
    )
    assert not any(item.enabled for item in iut.link.advertisers.values())
    result = iut.ut(hci.HCI_LE_Read_Local_Resolvable_Address_Command(1, PEER))
    assert bytes(result.local_resolvable_address) == bytes(6)


@pytest.mark.parametrize('policy', [0, 2, 3])
def test_unresolved_directed_rpa_uses_legacy_directed_report(iut, policy):
    """An unresolved directed RPA is reported only under policies 2 and 3 (Vol 4, Part
    E, 7.7.65.11).
    """
    if policy == 3:
        iut.ut(hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(1, PEER))
    scan_legacy(iut, policy=policy)
    iut.lt_tx(adv_direct_ind(target=HOST_RPA), channel=37)
    iut.run(1000)
    if policy == 0:
        iut.ut_rx_q_is_empty()
    else:
        event = iut.ut_rx(hci.HCI_LE_Directed_Advertising_Report_Event)
        (report,) = event.reports
        assert report.event_type == 1 and report.address == PEER
        assert report.direct_address_type == 1 and report.direct_address == HOST_RPA
        iut.ut_rx_q_is_empty()


def test_extended_set_does_not_inherit_the_global_random_address(iut):
    """An extended set does not fall back to the global random address (Vol 4, Part E,
    7.8.52, 7.8.53).
    """
    iut.ut(hci.HCI_LE_Set_Random_Address_Command(HOST_RPA))
    iut.ut(extended_parameters(own_address_type=1))
    enable_sets = hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0])
    iut.ut(enable_sets, 0x12)
    iut.ut(hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(0, HOST_RPA))
    iut.ut(enable_sets)
    iut.run(1)
    assert iut.link.advertisers[0].address == HOST_RPA


def _add_local_irk(iut):
    iut.ut(
        hci.HCI_LE_Add_Device_To_Resolving_List_Command(
            1, PEER, bytes(16), bytes(range(16))
        )
    )


@pytest.mark.parametrize('extended', [False, True])
def test_scan_enable_requires_random_address_despite_local_irk(iut, extended):
    """Verify that scan enable rejects Own_Address_Type 0x03 while the random address is
    unset, although the resolving list holds a Local IRK; scanning has no peer that
    could supply a matching entry (Vol 4, Part E, 7.8.11 and 7.8.65).
    """
    _add_local_irk(iut)
    if extended:
        iut.ut(
            hci.HCI_LE_Set_Extended_Scan_Parameters_Command(3, 0, 1, [0], [16], [16])
        )
        enable_scan = hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 0, 0, 0)
    else:
        iut.ut(hci.HCI_LE_Set_Scan_Parameters_Command(0, 16, 16, 3, 0))
        enable_scan = hci.HCI_LE_Set_Scan_Enable_Command(1, 0)
    iut.ut(enable_scan, 0x12)
    assert iut.link.scan is None
    iut.ut(hci.HCI_LE_Set_Random_Address_Command(HOST_RPA))
    iut.ut(enable_scan)
    assert iut.link.scan is not None


@pytest.mark.parametrize(
    'policy,status', [(0, 0x00), (1, 0x12)], ids=['peer-entry', 'accept-list']
)
def test_initiating_own_type_3_uses_peer_entry_only_for_policy_0(iut, policy, status):
    """Verify that Create Connection with Own_Address_Type 0x03 and an unset random
    address succeeds when Peer_Address has a resolving-list entry with a Local IRK under
    policy 0x00, but fails under the Filter Accept List policy, where Peer_Address is
    ignored (Vol 4, Part E, 7.8.12).
    """
    _add_local_irk(iut)
    iut.ut(
        hci.HCI_LE_Create_Connection_Command(
            le_scan_interval=16,
            le_scan_window=16,
            initiator_filter_policy=policy,
            peer_address_type=1,
            peer_address=PEER,
            own_address_type=3,
            connection_interval_min=24,
            connection_interval_max=24,
            max_latency=0,
            supervision_timeout=100,
            min_ce_length=0,
            max_ce_length=0,
        ),
        status,
    )
    assert (iut.link.initiating is not None) == (status == 0)
