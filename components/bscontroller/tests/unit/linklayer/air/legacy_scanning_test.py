# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Legacy scanning and initiating states (Core Vol 6, Part B, 4.4.3, 4.4.4;
Vol 4, Part E, 7.8.10-7.8.13).

Matrix: {passive, active} x {ADV_IND, ADV_SCAN_IND, ADV_NONCONN_IND,
ADV_DIRECT_IND, SCAN_RSP} x {reported, filtered, malformed, duplicate}, the
active-scan backoff, and initiating {undirected, directed, filtered, cancel}.

Here the IUT scans or initiates and the Lower Tester plays the advertiser.
Scenarios run on the ``air/harness.py`` harness: ``ut`` drives HCI, ``lt_tx``
scripts the advertiser's PDU for the IUT's next listen window, ``lt_rx`` reads
the IUT's SCAN_REQ or CONNECT_IND, ``ut_rx_report`` pops advertising reports, and
``run`` advances the clock. The advertiser side lives in
``legacy_advertising_test.py``; the extended equivalents in
``extended_scanning_test.py``.
"""

import pytest

from bscontroller.hci import HCI_LE_SCAN_INTERVAL_UNIT_US
from bscontroller.linklayer import LL_IFS_US, PDU_ADV_CONNECT_SIZE
from bscontroller.linklayer.connection import Connection
from bscontroller.linklayer.parameters import Parameters
from bscontroller.linklayer.scheduler import RadioReservation
from bscontroller.linklayer.state import Role
from bscontroller.radio.base import Phy
from tests.unit.linklayer.air.advertising import (
    SCAN_WINDOW,
    create_connection,
    scan_legacy,
)
from tests.unit.linklayer.air.harness import (
    CONNECT_PARAMETERS,
    IUT_ADDRESS,
    OTHER,
    PEER,
    PUBLIC_PEER,
    ErrorCode,
    PduType,
    address_of,
    adv_direct_ind,
    adv_ind,
    adv_nonconn_ind,
    adv_scan_ind,
    hci,
    scan_rsp,
    scan_window,
)

ReportType = hci.HCI_LE_Advertising_Report_Event.EventType
WINDOW_US = SCAN_WINDOW * HCI_LE_SCAN_INTERVAL_UNIT_US
CONNECTED = hci.HCI_LE_Enhanced_Connection_Complete_Event
FLUSH_TIMEOUT_US = 625  # One HCI automatic flush timeout slot.


def stop(iut):
    iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(0, 0))


def accept(iut, address):
    iut.ut(
        hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(
            address.address_type, address
        )
    )


# ---------------------------------------------------------------------------
# Passive scanning
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'pdu,report_type',
    [
        (adv_ind(data=b'\x02\x01\x06'), ReportType.ADV_IND),
        (adv_scan_ind(data=b'\x02\x01\x06'), ReportType.ADV_SCAN_IND),
        (adv_nonconn_ind(data=b'\x02\x01\x06'), ReportType.ADV_NONCONN_IND),
    ],
)
def test_passive_reports_undirected(iut, pdu, report_type):
    """Passive scanning reports each undirected PDU and never transmits (Vol 6, Part B,
    4.4.3.1; Vol 4, Part E, 7.7.65.2).
    """
    scan_legacy(iut)
    iut.lt_tx(pdu, rssi=-55.4)
    iut.run(WINDOW_US)
    iut.ut_rx_report(
        event_type=report_type, address=PEER, data=b'\x02\x01\x06', rssi=-55
    )
    iut.ut_rx_q_is_empty()
    # Passive scanning never transmits.
    iut.lt_rx_q_is_empty()


def queue_flushable_acl(iut):
    connection = Connection(
        iut.link, CONNECT_PARAMETERS, OTHER, Role.CENTRAL, iut.now_us
    )
    iut.link.connections[connection.handle] = connection
    connection.establish()
    iut.ut_rx(CONNECTED)
    iut.ut_rx(hci.HCI_LE_Channel_Selection_Algorithm_Event)
    iut.ut(hci.HCI_Write_Automatic_Flush_Timeout_Command(connection.handle, 1))
    data = b'\x01\x00\x04\x00\x1e'
    iut.controller.on_packet(
        bytes(
            hci.HCI_AclDataPacket(
                connection.handle, hci.HCI_ACL_PB_FIRST_FLUSHABLE, 0, len(data), data
            )
        )
    )
    return connection


def test_acl_flush_expiry_does_not_interrupt_passive_scanning(iut):
    """Catch a broadcast whose access address spans the software deadline."""
    scan_legacy(iut)
    connection = queue_flushable_acl(iut)
    iut.lt_tx(adv_nonconn_ind(), channel=37, at=FLUSH_TIMEOUT_US - 25)

    iut.run(FLUSH_TIMEOUT_US + 200)

    iut.ut_rx_report(event_type=ReportType.ADV_NONCONN_IND, address=PEER)
    (completed,) = iut.events
    assert isinstance(completed, hci.HCI_Number_Of_Completed_Packets_Event)
    assert completed.connection_handles == [connection.handle]
    assert completed.num_completed_packets == [1]
    iut.lt_rx_q_is_empty()


@pytest.mark.parametrize('scanning', [False, True], ids=['idle', 'scan-gap'])
def test_idle_phy_releases_acl_credit_at_flush_deadline(iut, scanning):
    if scanning:
        scan_legacy(iut, window=4)
    # A 2.5-ms scan window has closed when the ACL packet is queued.
    iut.run(3000)
    connection = queue_flushable_acl(iut)
    deadline = iut.now_us + FLUSH_TIMEOUT_US
    completed_at = []

    def record_completion(packet):
        assert isinstance(packet, hci.HCI_Number_Of_Completed_Packets_Event)
        assert packet.connection_handles == [connection.handle]
        assert packet.num_completed_packets == [1]
        completed_at.append(iut.now_us)

    iut.controller.send_hci_packet = record_completion
    iut.run(FLUSH_TIMEOUT_US + 100)

    assert completed_at == [deadline]
    iut.lt_rx_q_is_empty()


def test_passive_reports_directed_to_us_without_data(iut):
    """Passive scanning reports a directed PDU aimed at us, but not at others (Vol 6,
    Part B, 4.4.3.1).
    """
    scan_legacy(iut)
    iut.lt_tx(adv_direct_ind())
    iut.lt_tx(adv_direct_ind(target=OTHER))
    iut.run(2 * WINDOW_US)
    iut.ut_rx_report(event_type=ReportType.ADV_DIRECT_IND, address=PEER, data=b'')
    iut.ut_rx_q_is_empty()


@pytest.mark.parametrize(
    'pdu',
    [
        adv_ind()[:7],  # shorter than an address
        bytes([PduType.ADV_IND, 40]) + bytes(40),  # longer than 37 octets
        bytes([PduType.ADV_IND, 10]) + bytes(6),  # length mismatch
        bytes([PduType.CONNECT_IND, 6]) + bytes(6),  # not an advertising PDU
        bytes([PduType.ADV_DIRECT_IND, 6]) + bytes(6),  # direct without target
    ],
    ids=['short', 'long', 'length', 'type', 'direct-short'],
)
def test_malformed_pdu_is_not_reported(iut, pdu):
    """A malformed advertising PDU is dropped without a report (Vol 6, Part B,
    2.3.1).
    """
    scan_legacy(iut)
    iut.lt_tx(pdu)
    iut.run(WINDOW_US)
    iut.ut_rx_q_is_empty()


def test_bad_crc_is_not_reported(iut):
    """A CRC-failed advertisement is not reported (Vol 6, Part B, 4.4.3.1)."""
    scan_legacy(iut)
    iut.lt_tx(adv_ind(), valid_crc=False)
    iut.run(WINDOW_US)
    iut.ut_rx_q_is_empty()


@pytest.mark.parametrize('listed', [False, True])
def test_filter_accept_list_policy(iut, listed):
    """Filtered scanning reports only Filter Accept List advertisers (Vol 4, Part E,
    7.8.10).
    """
    if listed:
        accept(iut, PEER)
    scan_legacy(iut, policy=1)
    iut.lt_tx(adv_ind())
    iut.lt_tx(adv_ind(OTHER))
    iut.run(2 * WINDOW_US)
    reports = iut.reports()
    assert [report.address for report in reports] == ([PEER] if listed else [])


def test_filter_matches_address_type(iut):
    """Filter Accept List matching distinguishes the address type (Vol 4, Part E,
    7.8.10).
    """
    accept(iut, hci.Address(bytes(PEER), hci.AddressType.PUBLIC_DEVICE))
    scan_legacy(iut, policy=1)
    iut.lt_tx(adv_ind())
    iut.run(WINDOW_US)
    iut.ut_rx_q_is_empty()


@pytest.mark.parametrize('duplicates', [0, 1])
def test_duplicate_filtering(iut, duplicates):
    """Duplicate filtering suppresses repeats from the same address (Core Vol 6, Part B,
    4.4.3.5).
    """
    scan_legacy(iut, duplicates=duplicates)
    for _ in range(3):
        iut.lt_tx(adv_ind(data=b'same'))
    iut.lt_tx(adv_ind(data=b'changed'))
    iut.run(4 * WINDOW_US)
    data = [report.data for report in iut.reports()]
    assert data == ([b'same'] if duplicates else [b'same'] * 3 + [b'changed'])


def test_duplicate_filter_resets_on_reenable(iut):
    """Re-enabling scanning clears the duplicate filter (Vol 4, Part E, 7.8.11)."""
    scan_legacy(iut, duplicates=1)
    iut.lt_tx(adv_ind())
    iut.run(WINDOW_US)
    iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(0, 0xFF))
    iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(1, 1))
    iut.lt_tx(adv_ind())
    iut.run(WINDOW_US)
    assert len(iut.reports()) == 2


@pytest.mark.parametrize('duplicates', [0, 1])
def test_repeated_scan_enable_preserves_pending_scan_response(iut, duplicates):
    """Change Filter_Duplicates while the scanner waits for SCAN_RSP (7.8.11)."""
    scan_legacy(iut, active=True, duplicates=1 - duplicates)
    iut.lt_tx(adv_scan_ind(data=b'ad'))
    iut.lt_tx(scan_rsp(data=b'rsp'))
    window = scan_window(iut.link, iut.link.scan, iut.now_us + WINDOW_US)
    with iut.pause_radio(window, 'receive', occurrence=2):
        iut.ut_rx_report(event_type=ReportType.ADV_SCAN_IND, data=b'ad')
        iut.lt_rx(PduType.SCAN_REQ)
        iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(1, duplicates))
    iut.ut_rx_report(event_type=ReportType.SCAN_RSP, data=b'rsp')
    assert iut.ll.discovery.scan_parameters.backoff.successes == 1
    for _ in range(2):
        iut.lt_tx(adv_nonconn_ind(data=b'repeat'))
        iut.run(WINDOW_US)
    assert [entry.data for entry in iut.reports()] == [b'repeat'] * (2 - duplicates)


@pytest.mark.parametrize('action', ['disable', 'restart', 'reset'])
def test_scan_response_belongs_to_the_scan_that_sent_the_request(iut, action):
    """Release an active scanner while waiting for SCAN_RSP (Vol 6, Part B, 4.4.3.2)."""
    scan_legacy(iut, active=True)
    iut.lt_tx(adv_scan_ind(data=b'first'))
    iut.lt_tx(scan_rsp(data=b'old'))
    window = scan_window(iut.link, iut.link.scan, iut.now_us + WINDOW_US)
    with iut.pause_radio(window, 'receive', occurrence=2):
        iut.ut_rx_report(event_type=ReportType.ADV_SCAN_IND, data=b'first')
        iut.lt_rx(PduType.SCAN_REQ)
        if action == 'reset':
            iut.ut(hci.HCI_Reset_Command())
            iut.ut(hci.HCI_Set_Event_Mask_Command(b'\xff' * 8))
            iut.ut(hci.HCI_LE_Set_Event_Mask_Command(b'\xff' * 8))
            scan_legacy(iut, active=True)
        else:
            stop(iut)
            if action == 'restart':
                iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(1, 0))
        random_state = iut.link.random.getstate()
    assert iut.link.random.getstate() == random_state
    iut.ut_rx_q_is_empty()
    iut.lt_script_is_consumed()

    if action == 'disable':
        iut.ut(hci.HCI_LE_Set_Scan_Enable_Command(1, 0))
    assert iut.ll.discovery.scan_parameters.backoff.successes == 0
    iut.lt_tx(adv_scan_ind(data=b'second'))
    iut.lt_tx(scan_rsp(data=b'new'))
    iut.run(WINDOW_US)
    iut.lt_rx(PduType.SCAN_REQ)
    iut.ut_rx_report(event_type=ReportType.ADV_SCAN_IND, data=b'second')
    iut.ut_rx_report(event_type=ReportType.SCAN_RSP, data=b'new')
    assert iut.ll.discovery.scan_parameters.backoff.successes == 1
    iut.ut_rx_q_is_empty()


def test_scan_rotates_primary_channels_per_window(iut):
    """The scanner rotates across the primary channels window by window (Vol 6, Part B,
    4.4.3).
    """
    scan_legacy(iut)
    iut.run(3 * WINDOW_US)
    channels = [channel for _, _, channel, _ in iut.radio.listens]
    assert channels[:3] == [37, 38, 39]


def test_scan_window_gaps_do_not_listen(iut):
    """The scanner only listens within its window, not across the interval (Vol 6, Part
    B, 4.4.3; Vol 4, Part E, 7.8.10).
    """
    scan_legacy(iut, interval=4 * SCAN_WINDOW, window=SCAN_WINDOW)
    iut.run(4 * WINDOW_US)
    for start, end, _, _ in iut.radio.listens:
        assert start % (4 * WINDOW_US) < WINDOW_US
        assert end - start <= WINDOW_US


def test_disabled_scanner_does_not_listen_or_report(iut):
    """A disabled scanner neither listens nor reports (Vol 4, Part E, 7.8.11)."""
    scan_legacy(iut)
    stop(iut)
    iut.lt_tx(adv_ind())
    iut.run(WINDOW_US)
    assert not iut.radio.listens
    iut.ut_rx_q_is_empty()


# ---------------------------------------------------------------------------
# Active scanning (4.4.3.2)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('pdu', [adv_ind(data=b'adv'), adv_scan_ind(data=b'adv')])
def test_active_sends_scan_request_and_reports_response(iut, pdu):
    """Active scanning requests a scannable advertiser and reports the response (Vol 6,
    Part B, 4.4.3.2).
    """
    scan_legacy(iut, active=True)
    iut.lt_tx(pdu)
    iut.lt_tx(scan_rsp(data=b'rsp'))
    iut.run(WINDOW_US)
    request = iut.lt_rx(PduType.SCAN_REQ)
    advertisement = iut.radio.delivered[0]
    assert request.start_us == advertisement.end_us + LL_IFS_US
    assert address_of(request.pdu) == IUT_ADDRESS
    assert address_of(request.pdu, 8, rx=True) == PEER
    iut.ut_rx_report(data=b'adv')
    iut.ut_rx_report(event_type=ReportType.SCAN_RSP, address=PEER, data=b'rsp')
    iut.ut_rx_q_is_empty()


@pytest.mark.parametrize('pdu', [adv_nonconn_ind(), adv_direct_ind()])
def test_active_does_not_request_nonscannable(iut, pdu):
    """Active scanning does not request a non-scannable advertiser (Vol 6, Part B,
    4.4.3.2).
    """
    scan_legacy(iut, active=True)
    iut.lt_tx(pdu)
    iut.run(WINDOW_US)
    iut.lt_rx_q_is_empty()
    assert len(iut.reports()) == 1


@pytest.mark.parametrize(
    'response',
    [
        None,
        scan_rsp(OTHER, b'rsp'),
        scan_rsp(hci.Address(bytes(PEER), hci.AddressType.PUBLIC_DEVICE), b'rsp'),
        adv_ind(data=b'rsp'),
        bytes([PduType.SCAN_RSP | 0x40, 10]) + bytes(PEER) + b'rsp',
    ],
    ids=['none', 'other-advertiser', 'address-type', 'not-scan-rsp', 'length'],
)
def test_active_unmatched_response_is_a_failure(iut, response):
    """An unmatched or missing SCAN_RSP counts as a backoff failure (Vol 6, Part B,
    4.4.3.2, 4.4.3.3).
    """
    scan_legacy(iut, active=True)
    iut.lt_tx(adv_ind())
    if response is not None:
        iut.lt_tx(response)
    iut.run(WINDOW_US)
    iut.lt_rx(PduType.SCAN_REQ)
    # Only the advertisement is reported; the attempt counts as a failure.
    assert len(iut.reports()) == 1
    backoff = iut.ll.discovery.scan_parameters.backoff
    assert backoff.failures == 1 and backoff.successes == 0


def test_active_backoff_doubles_after_two_failures(iut):
    """Two scan-request failures double the backoff upper limit (Vol 6, Part B,
    4.4.3.3).
    """
    scan_legacy(iut, active=True)
    for _ in range(2):
        iut.lt_tx(adv_ind())
        iut.run(WINDOW_US)
    assert len(iut.lt_rx_all()) == 2
    backoff = iut.ll.discovery.scan_parameters.backoff
    assert backoff.upper_limit == 2 and 1 <= backoff.count <= 2


def test_active_backoff_suppresses_requests_until_count_reaches_zero(iut):
    """Backoff suppresses SCAN_REQs until the backoff count reaches zero (Vol 6, Part B,
    4.4.3.3).
    """
    scan_legacy(iut, active=True)
    iut.link.scan.backoff.count = 3
    for _ in range(3):
        iut.lt_tx(adv_ind())
        iut.run(WINDOW_US)
    # backoffCount 3 -> 2 -> 1 -> 0: only the third advertisement is requested.
    assert len(iut.lt_rx_all()) == 1
    assert len(iut.reports()) == 3


def test_active_scan_respects_filter_policy(iut):
    """Active scanning filters SCAN_REQ by the scanning filter policy (Vol 4, Part E,
    7.8.10).
    """
    scan_legacy(iut, active=True, policy=1)
    iut.lt_tx(adv_ind())
    iut.run(WINDOW_US)
    iut.lt_rx_q_is_empty()
    iut.ut_rx_q_is_empty()


# ---------------------------------------------------------------------------
# Scan command validation (7.8.10, 7.8.11)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'fields,status',
    [
        (dict(le_scan_type=2), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (
            dict(le_scan_interval=3, le_scan_window=3),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (dict(le_scan_interval=0x4001), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (
            dict(le_scan_window=SCAN_WINDOW + 1),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            dict(own_address_type=4),
            ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
        ),
        (
            dict(scanning_filter_policy=4),
            ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
        ),
    ],
)
def test_scan_parameter_validation(iut, fields, status):
    """Set Scan Parameters rejects invalid and unsupported fields (Vol 4, Part E,
    7.8.10).
    """
    values = dict(
        le_scan_type=0,
        le_scan_interval=SCAN_WINDOW,
        le_scan_window=SCAN_WINDOW,
        own_address_type=0,
        scanning_filter_policy=0,
    )
    iut.ut(hci.HCI_LE_Set_Scan_Parameters_Command(**(values | fields)), status)


def test_scan_parameters_disallowed_while_scanning(iut):
    """Set Scan Parameters is disallowed while scanning (Vol 4, Part E, 7.8.10)."""
    scan_legacy(iut)
    iut.ut(
        hci.HCI_LE_Set_Scan_Parameters_Command(0, SCAN_WINDOW, SCAN_WINDOW, 0, 0),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )


@pytest.mark.parametrize('enable,duplicates', [(2, 0), (1, 2)])
def test_scan_enable_validation(iut, enable, duplicates):
    """Set Scan Enable rejects bad enable and duplicate-filter values (Vol 4, Part E,
    7.8.11).
    """
    iut.ut(
        hci.HCI_LE_Set_Scan_Enable_Command(enable, duplicates),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_filter_list_is_locked_while_in_use(iut):
    """The Filter Accept List cannot be edited while in use (Vol 4, Part E, 7.8.15)."""
    scan_legacy(iut, policy=1)
    iut.ut(
        hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(PEER.address_type, PEER),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    stop(iut)
    accept(iut, PEER)


def test_filter_list_capacity_and_edits(iut):
    """Verify that the Filter Accept List fills to its reported size, treats a re-add of
    an existing entry as no new entry, rejects an add past capacity, and supports
    remove, clear and re-add, while rejecting an invalid address type (Vol 4, Part E,
    7.8.14-7.8.17).
    """
    size = iut.ut(
        hci.HCI_LE_Read_Filter_Accept_List_Size_Command()
    ).filter_accept_list_size
    for index in range(size):
        accept(
            iut,
            hci.Address(f'C0:00:00:00:00:{index:02X}', hci.AddressType.RANDOM_DEVICE),
        )
    # Re-adding an existing entry is not a new entry.
    accept(iut, hci.Address('C0:00:00:00:00:00', hci.AddressType.RANDOM_DEVICE))
    iut.ut(
        hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(PEER.address_type, PEER),
        ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR,
    )
    iut.ut(
        hci.HCI_LE_Remove_Device_From_Filter_Accept_List_Command(
            PEER.address_type, PEER
        )
    )
    iut.ut(hci.HCI_LE_Clear_Filter_Accept_List_Command())
    accept(iut, PEER)
    iut.ut(
        hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(3, PEER),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_anonymous_filter_entry_ignores_address_bytes(iut):
    """An anonymous Filter Accept List entry is stored with a zero address (Vol 4, Part
    E, 7.8.16).
    """
    iut.ut(
        hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(
            hci.AddressType.ANONYMOUS, PEER
        )
    )
    assert hci.Address(bytes(6), hci.AddressType.ANONYMOUS) in iut.link.accept_list


# ---------------------------------------------------------------------------
# Initiating (4.4.4)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'pdu', [adv_ind(), adv_direct_ind()], ids=['undirected', 'directed']
)
def test_initiate_sends_connect_ind_and_becomes_central(iut, pdu):
    """Verify that an initiator sends a CONNECT_IND one T_IFS after an eligible
    advertisement, carrying the Host connection parameters and a one-unit transmit
    window, picks CSA #2 when the advertiser's ChSel bit is set, and completes as
    Central with a Channel Selection Algorithm event (Vol 6, Part B, 4.4.4; Vol 4, Part
    E, 7.8.12).
    """
    create_connection(iut)
    iut.lt_tx(pdu)
    iut.run(WINDOW_US)
    request = iut.lt_rx(PduType.CONNECT_IND)
    advertisement = iut.radio.delivered[0]
    assert request.start_us == advertisement.end_us + LL_IFS_US
    assert address_of(request.pdu) == IUT_ADDRESS
    assert address_of(request.pdu, 8, rx=True) == PEER
    parameters = Parameters.decode(request.pdu[14:])
    assert parameters.interval == 24 and parameters.timeout == 100
    assert parameters.window_size == 1
    # The peer's ChSel bit selects CSA #2 for the new connection.
    assert bool(request.pdu[0] & 0x20) == bool(pdu[0] & 0x20)
    event = iut.ut_rx(CONNECTED, status=0, role=hci.Role.CENTRAL, peer_address=PEER)
    iut.ut_rx(
        hci.HCI_LE_Channel_Selection_Algorithm_Event,
        connection_handle=event.connection_handle,
        channel_selection_algorithm=int(bool(pdu[0] & 0x20)),
    )
    iut.ut_rx_q_is_empty()
    assert iut.link.initiating is None


@pytest.mark.parametrize('spare_us', [-1, 0], ids=['overlaps-acl', 'fits'])
def test_connect_ind_requires_room_before_acl_reservation(iut, monkeypatch, spare_us):
    """An eligible ADV_IND leads to CONNECT_IND only if its TX fits before an ACL."""
    create_connection(iut)
    advertisement = adv_ind()
    start_us = iut.now_us + 1000
    request_end = (
        start_us
        + Phy.LE_1M.airtime_us(len(advertisement))
        + LL_IFS_US
        + Phy.LE_1M.airtime_us(PDU_ADV_CONNECT_SIZE)
    )
    reservation = RadioReservation(request_end + spare_us, 200)
    monkeypatch.setattr(iut.link.resource, '_reservations', lambda _: [reservation])
    iut.lt_tx(advertisement, at=start_us)

    initiator = iut.link.initiating
    iut.call(scan_window(iut.link, initiator, reservation.start_us))

    if spare_us < 0:
        iut.lt_rx_q_is_empty()
        iut.ut_rx_q_is_empty()
        assert iut.link.initiating is initiator
    else:
        assert iut.lt_rx(PduType.CONNECT_IND).end_us == reservation.start_us
        iut.ut_rx(CONNECTED, status=0, role=hci.Role.CENTRAL, peer_address=PEER)


@pytest.mark.parametrize(
    'pdu',
    [
        adv_ind(OTHER),
        adv_scan_ind(),
        adv_nonconn_ind(),
        adv_direct_ind(target=OTHER),
        adv_ind(PUBLIC_PEER),
        adv_ind()[:7],
    ],
    ids=['other', 'scannable', 'nonconn', 'direct-other', 'type', 'malformed'],
)
def test_initiate_ignores_ineligible_advertisements(iut, pdu):
    """Initiating ignores advertisements it cannot connect to (Vol 6, Part B, 4.4.4)."""
    create_connection(iut)
    iut.lt_tx(pdu)
    iut.run(WINDOW_US)
    iut.lt_rx_q_is_empty()
    iut.ut_rx_q_is_empty()
    assert iut.link.initiating is not None


@pytest.mark.parametrize('listed', [False, True])
def test_initiate_with_filter_accept_list(iut, listed):
    """Filtered initiating connects only to a listed advertiser (Vol 4, Part
    E, 7.8.12).
    """
    if listed:
        accept(iut, OTHER)
    create_connection(iut, policy=1)
    iut.lt_tx(adv_ind(OTHER))
    iut.run(WINDOW_US)
    if listed:
        iut.lt_rx(PduType.CONNECT_IND)
        iut.ut_rx(CONNECTED, status=0, peer_address=OTHER)
    else:
        iut.lt_rx_q_is_empty()


def test_initiate_cancel(iut):
    """Create Connection Cancel aborts initiating and reports it (Vol 4, Part E,
    7.8.13).
    """
    create_connection(iut)
    iut.ut(hci.HCI_LE_Create_Connection_Cancel_Command())
    iut.run(1)  # The cancellation event is delivered after Command Complete.
    iut.ut_rx(CONNECTED, status=ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR)
    iut.lt_tx(adv_ind())
    iut.run(WINDOW_US)
    iut.lt_rx_q_is_empty()
    iut.ut(
        hci.HCI_LE_Create_Connection_Cancel_Command(),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )


def test_initiate_busy_and_existing_connection(iut):
    """Create Connection is disallowed while busy or already connected (Vol 4, Part E,
    7.8.12).
    """
    create_connection(iut)
    # A second request while one is pending is disallowed (7.8.12).
    create_connection(iut, OTHER, status=ErrorCode.COMMAND_DISALLOWED_ERROR)
    iut.lt_tx(adv_ind())
    iut.run(WINDOW_US)
    iut.ut_rx(CONNECTED, status=0)
    iut.ut_rx(hci.HCI_LE_Channel_Selection_Algorithm_Event)
    create_connection(iut, status=ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR)


@pytest.mark.parametrize(
    'changes',
    [
        dict(le_scan_window=SCAN_WINDOW + 1),
        dict(connection_interval_min=5),
        dict(connection_interval_min=50, connection_interval_max=40),
        dict(supervision_timeout=5),
        dict(min_ce_length=2, max_ce_length=1),
    ],
)
def test_create_connection_validation(iut, changes):
    """Create Connection rejects invalid parameter sets (Vol 4, Part E, 7.8.12)."""
    create_connection(iut, status=ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR, **changes)
    assert iut.link.initiating is None


def test_scanning_and_initiating_share_the_radio(iut):
    """Scanning and initiating alternate on the shared radio (Vol 6, Part B,
    4.4.3-4.4.4).
    """
    scan_legacy(iut)
    create_connection(iut)
    iut.run(4 * WINDOW_US)
    # The scanner context alternates between the two roles.
    assert len(iut.radio.listens) >= 2
