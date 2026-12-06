# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""A Host command that stops a role just before its PDU keeps it off air.

In the Controller's thread, the work due before a radio operation runs first:
a Host command there can end the role that planned the operation. The paused
radio call below stands for that moment. The PDU must then not be sent, so
that what reaches the air agrees with the Host's completed command.
"""

from bscontroller.hci import HCI_LE_SCAN_INTERVAL_UNIT_US
from bscontroller.linklayer.advertising_pdu import AdvertisingMode
from tests.unit.linklayer.air.advertising import (
    SCAN_WINDOW,
    configure_extended,
    create_connection,
    create_extended_connection,
    enable_extended,
    scan_legacy,
)
from tests.unit.linklayer.air.extended_scanning_test import (
    AUX_CHANNEL,
    auxiliary,
    connect_response,
    primary,
    send_event,
)
from tests.unit.linklayer.air.harness import (
    PEER,
    ErrorCode,
    PduType,
    adv_ind,
    hci,
    scan_window,
)

WINDOW_US = SCAN_WINDOW * HCI_LE_SCAN_INTERVAL_UNIT_US
CONNECTED = hci.HCI_LE_Enhanced_Connection_Complete_Event


def initiating_window(iut):
    return scan_window(iut.link, iut.link.initiating, iut.now_us + WINDOW_US)


def test_cancel_just_before_connect_ind_sends_nothing(iut):
    """Create Connection Cancel before CONNECT_IND keeps it off air (7.8.13).

    Expected:
        - The cancel succeeds and reports Unknown Connection Identifier.
        - No CONNECT_IND is sent and no connection exists.
    """
    create_connection(iut)
    iut.lt_tx(adv_ind())
    with iut.pause_radio(initiating_window(iut), 'transmit'):
        iut.ut(hci.HCI_LE_Create_Connection_Cancel_Command())
    iut.lt_rx_q_is_empty()
    assert not iut.link.connections
    iut.ut_rx(CONNECTED, status=ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR)
    iut.ut_rx_q_is_empty()


def test_cancel_just_before_aux_connect_req_sends_nothing(iut):
    """Create Connection Cancel before AUX_CONNECT_REQ keeps it off air.

    Expected:
        - The cancel succeeds and reports Unknown Connection Identifier.
        - No AUX_CONNECT_REQ is sent and no connection exists.
    """
    create_extended_connection(iut)
    mode = AdvertisingMode.CONNECTABLE
    send_event(iut, primary(mode), auxiliary(mode=mode))
    with iut.pause_radio(initiating_window(iut), 'transmit'):
        iut.ut(hci.HCI_LE_Create_Connection_Cancel_Command())
    iut.lt_rx_q_is_empty()
    assert not iut.link.connections
    iut.ut_rx(CONNECTED, status=ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR)
    iut.ut_rx_q_is_empty()


def test_cancel_while_aux_connect_rsp_is_due_cannot_stop_it(iut):
    """A sent AUX_CONNECT_REQ commits the initiation until its response.

    The advertiser that answers becomes the Peripheral, so the Controller
    cannot report a successful cancel (Vol 4, Part E, 7.8.13).

    Expected:
        - The cancel fails with Command Disallowed.
        - The response creates the Central connection, as the Host learns.
    """
    create_extended_connection(iut)
    mode = AdvertisingMode.CONNECTABLE
    send_event(iut, primary(mode), auxiliary(mode=mode))
    iut.lt_tx(connect_response(), channel=AUX_CHANNEL)
    with iut.pause_radio(initiating_window(iut), 'receive', occurrence=3):
        iut.lt_rx(PduType.CONNECT_IND)
        iut.ut(
            hci.HCI_LE_Create_Connection_Cancel_Command(),
            ErrorCode.COMMAND_DISALLOWED_ERROR,
        )
    assert iut.link.connections
    iut.ut_rx(CONNECTED, status=0, peer_address=PEER)


def test_disable_just_before_aux_adv_ind_sends_nothing(iut):
    """Disabling a set between ADV_EXT_IND and AUX_ADV_IND ends the event.

    Expected:
        - Only the ADV_EXT_IND is on air; no AUX_ADV_IND follows the disable.
    """
    configure_extended(iut, data=b'data', primary_advertising_channel_map=1)
    enable_extended(iut)
    event = iut.link.advance_to_us(iut.now_us + 1)
    with iut.pause_radio(event, 'transmit', occurrence=2):
        enable_extended(iut, on=0)
    assert [packet.kind for packet in iut.lt_rx_all()] == [PduType.ADV_EXT_IND]


def test_disable_just_before_scan_req_sends_nothing(iut):
    """Disabling active scanning after an ADV_IND keeps SCAN_REQ off air.

    Expected:
        - No SCAN_REQ follows the disable.
    """
    scan_legacy(iut, active=True)
    iut.lt_tx(adv_ind())
    window = scan_window(iut.link, iut.link.scan, iut.now_us + WINDOW_US)
    with iut.pause_radio(window, 'transmit'):
        iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(0, 0))
    iut.lt_rx_q_is_empty()
