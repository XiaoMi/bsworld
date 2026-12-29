# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Extended advertising state (Core Vol 6, Part B, 4.4.2.2.2, 4.4.2.5.2,
4.4.2.7; Vol 4, Part E, 7.8.53-7.8.61).

Matrix: {non-connectable/non-scannable, scannable, connectable, anonymous,
directed, legacy PDUs} x {AUX chain layout, AUX_SCAN_REQ, AUX_CONNECT_REQ,
filtered, wrong target} x {duration, max events, removal, sets}.

The IUT advertises with extended sets; the Lower Tester plays the scanner or
initiator. Scenarios run on the ``air/harness.py`` harness and read ADV_EXT_IND
on primary channels plus AUX_ADV_IND / AUX_CHAIN_IND / AUX_SCAN_RSP /
AUX_CONNECT_RSP on the secondary channel. Fragmentation and airtime are covered
in ``extended_codec_test.py``, scanning and initiation in
``extended_scanning_test.py``, and periodic advertising in ``periodic_test.py``.
"""

from itertools import pairwise

import pytest

from bscontroller.hci import HCI_LE_ADV_INTERVAL_UNIT_US
from bscontroller.linklayer import (
    LL_IFS_US,
    LL_MAFS_US,
    AdvertisingMode,
)
from bscontroller.linklayer.advertising_pdu import ExtendedPdu
from bscontroller.radio.base import RADIO_SWITCH_TIME_US, Phy
from tests.unit.linklayer.air.advertising import (
    EXTENDED_INTERVAL,
    Operation,
    configure_extended,
    enable_extended,
    extended_parameters,
    split_primary_auxiliary,
)
from tests.unit.linklayer.air.harness import (
    CONNECT_PARAMETERS,
    IUT_ADDRESS,
    OTHER,
    PEER,
    ErrorCode,
    PduType,
    connect_ind,
    hci,
    scan_req,
)

Properties = (
    hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.AdvertisingProperties
)
INTERVAL_US = EXTENDED_INTERVAL * HCI_LE_ADV_INTERVAL_UNIT_US
TERMINATED = hci.HCI_LE_Advertising_Set_Terminated_Event
CONNECTED = hci.HCI_LE_Enhanced_Connection_Complete_Event
CONNECTABLE = Properties.CONNECTABLE_ADVERTISING
SCANNABLE = Properties.SCANNABLE_ADVERTISING
DIRECTED = Properties.DIRECTED_ADVERTISING


def one_event(iut):
    iut.run(1)
    return iut.lt_rx_all()


# ---------------------------------------------------------------------------
# Event layout (4.4.2.2.2)
# ---------------------------------------------------------------------------
def test_tx_path_compensation_changes_the_radiated_power_and_header(iut):
    """A TX path gain applies to the radio and the advertising TxPower field (Core Vol
    4, Part E, 7.8.76).
    """
    configure_extended(iut, Properties.INCLUDE_TX_POWER, advertising_tx_power=-8)
    iut.ut(hci.HCI_LE_Write_RF_Path_Compensation_Command(50, 0))
    enable_extended(iut)
    primary, auxiliary = split_primary_auxiliary(one_event(iut))
    assert primary
    (advertisement,) = auxiliary
    assert all(packet.power_dbm == -3 for packet in (*primary, advertisement))
    assert ExtendedPdu.decode(advertisement.pdu).tx_power == -3


@pytest.mark.parametrize('primary_phy', [Phy.LE_1M, Phy.LE_CODED])
@pytest.mark.parametrize('secondary_phy', list(Phy))
@pytest.mark.parametrize('channel_map', [1, 5, 7])
def test_primary_points_every_channel_to_one_auxiliary(
    iut, primary_phy, secondary_phy, channel_map
):
    """Verify that an extended event sends one ADV_EXT_IND per mapped primary channel,
    each carrying only ADI and an AuxPtr (no address, no data) on the primary PHY, all
    pointing to one AUX_ADV_IND on the secondary channel and PHY at least T_MAFS later,
    and that the AUX_ADV_IND carries the address, data and matching ADI (Vol 6, Part B,
    2.3.4, 4.4.2.2.2).
    """
    configure_extended(
        iut,
        data=b'\x02\x01\x06',
        primary_advertising_phy=primary_phy,
        secondary_advertising_phy=secondary_phy,
        primary_advertising_channel_map=channel_map,
    )
    enable_extended(iut)
    primary, (auxiliary,) = split_primary_auxiliary(one_event(iut))
    assert len(primary) == channel_map.bit_count()
    for previous, current in pairwise(primary):
        assert current.start_us - previous.end_us == RADIO_SWITCH_TIME_US
    for packet in primary:
        ext = packet.ext
        assert packet.kind == PduType.ADV_EXT_IND and packet.phy == primary_phy
        # ADV_EXT_IND carries only ADI and AuxPtr: no address, no data.
        assert ext.address is None and ext.data == b'' and ext.adi >> 12 == 5
        assert ext.aux_ptr.phy == secondary_phy
        assert ext.aux_ptr.channel == auxiliary.channel
        start = packet.start_us + ext.aux_ptr.offset_us
        assert start <= auxiliary.start_us < start + ext.aux_ptr.unit_us
        assert auxiliary.start_us - packet.end_us >= LL_MAFS_US
    aux = auxiliary.ext
    assert auxiliary.phy == secondary_phy
    assert aux.address == bytes(IUT_ADDRESS) and aux.data == b'\x02\x01\x06'
    assert aux.adi == primary[0].ext.adi


@pytest.mark.parametrize('size', [0, 245, 246, 1000, 1650])
def test_long_data_uses_aux_chain(iut, size):
    """Verify that AdvData too large for one PDU is split across an AUX_ADV_IND and
    AUX_CHAIN_IND chain whose payloads reassemble to the input, with each continuation
    spaced by its AuxPtr offset (at least T_MAFS after the previous PDU), keeping the
    ADI but dropping the address, and the last PDU carrying no AuxPtr (Vol 6, Part B,
    2.3.4, 4.4.2.2.2).
    """
    data = bytes(index % 251 for index in range(size))
    iut.ut(extended_parameters())
    for offset in range(0, max(1, size), 251):
        chunk = data[offset : offset + 251]
        operation = (
            Operation.COMPLETE_DATA
            if size <= 251
            else Operation.FIRST_FRAGMENT
            if offset == 0
            else Operation.LAST_FRAGMENT
            if offset + 251 >= size
            else Operation.INTERMEDIATE_FRAGMENT
        )
        iut.ut(hci.HCI_LE_Set_Extended_Advertising_Data_Command(0, operation, 0, chunk))
    enable_extended(iut)
    _, chain = split_primary_auxiliary(one_event(iut))
    assert b''.join(packet.ext.data for packet in chain) == data
    for previous, current in pairwise(chain):
        pointer = previous.ext.aux_ptr
        assert current.start_us == previous.start_us + pointer.offset_us
        assert current.start_us - previous.end_us >= LL_MAFS_US
        # Continuations keep the ADI but not the address (2.3.4).
        assert current.ext.address is None and current.ext.adi == chain[0].ext.adi
    assert chain[-1].ext.aux_ptr is None


def test_tx_power_and_anonymous_fields(iut):
    """Anonymous advertising omits the address and reports TxPower (Vol 6, Part B,
    2.3.4.1, 4.4.2.2.2).
    """
    configure_extended(
        iut,
        Properties.ANONYMOUS_ADVERTISING | Properties.INCLUDE_TX_POWER,
        data=b'x',
        advertising_tx_power=-8,
    )
    enable_extended(iut)
    primary, (auxiliary,) = split_primary_auxiliary(one_event(iut))
    assert auxiliary.ext.address is None
    assert auxiliary.ext.tx_power == -8
    assert all(packet.power_dbm == -8 for packet in primary + [auxiliary])


def test_did_changes_when_data_changes(iut):
    """Changing AdvData renews the DID but keeps the SID (Vol 6, Part B, 2.3.4.1)."""
    configure_extended(iut, data=b'old')
    enable_extended(iut)
    _, (first,) = split_primary_auxiliary(one_event(iut))
    iut.ut(
        hci.HCI_LE_Set_Extended_Advertising_Data_Command(
            0, Operation.COMPLETE_DATA, 0, b'new'
        )
    )
    iut.run(INTERVAL_US + 10_001)
    _, (second,) = split_primary_auxiliary(iut.lt_rx_all())
    assert second.ext.data == b'new'
    assert second.ext.adi & 0xFFF != first.ext.adi & 0xFFF
    assert second.ext.adi >> 12 == first.ext.adi >> 12


def test_unchanged_data_operation_renews_did_only(iut):
    """The Unchanged Data operation renews the DID without touching the data (Vol 4,
    Part E, 7.8.54).
    """
    configure_extended(iut, data=b'same')
    enable_extended(iut)
    _, (first,) = split_primary_auxiliary(one_event(iut))
    iut.ut(
        hci.HCI_LE_Set_Extended_Advertising_Data_Command(
            0, Operation.UNCHANGED_DATA, 0, b''
        )
    )
    iut.run(INTERVAL_US + 10_001)
    _, (second,) = split_primary_auxiliary(iut.lt_rx_all())
    assert second.ext.data == b'same' and second.ext.adi != first.ext.adi


def test_extended_event_keeps_adi_and_data_when_host_updates_them(iut):
    """One advertising event uses the same DID and payload on every channel."""
    configure_extended(iut, data=b'old')
    enable_extended(iut)
    with iut.pause_radio(
        iut.link.advance_to_us(iut.now_us + 1), 'transmit', occurrence=3
    ):
        iut.ut(
            hci.HCI_LE_Set_Extended_Advertising_Data_Command(
                0, Operation.COMPLETE_DATA, 0, b'new'
            )
        )
    first = iut.lt_rx_all()
    assert [packet.channel for packet in first[:3]] == [37, 38, 39]
    old_adi = first[0].ext.adi
    assert old_adi is not None
    assert [packet.ext.adi for packet in first] == [old_adi] * 4
    assert first[-1].ext.data == b'old'

    iut.run_until(iut.link.advertisers[0].next_us)
    second = iut.lt_rx_all()
    assert second[-1].ext.data == b'new'
    assert second[-1].ext.adi != old_adi


@pytest.mark.parametrize(
    'properties,pdu_type',
    [
        (Properties.USE_LEGACY_ADVERTISING_PDUS, PduType.ADV_NONCONN_IND),
        (Properties.USE_LEGACY_ADVERTISING_PDUS | SCANNABLE, PduType.ADV_SCAN_IND),
        (
            Properties.USE_LEGACY_ADVERTISING_PDUS | SCANNABLE | CONNECTABLE,
            PduType.ADV_IND,
        ),
    ],
)
def test_legacy_pdus_through_extended_commands(iut, properties, pdu_type):
    """Legacy-PDU extended sets emit legacy advertising on all channels (Vol 6, Part B,
    4.4.2.2.2; Vol 4, Part E, 7.8.53).
    """
    configure_extended(iut, properties, data=b'legacy')
    enable_extended(iut)
    packets = one_event(iut)
    assert [packet.kind for packet in packets] == [pdu_type] * 3
    assert packets[0].pdu[8:] == b'legacy'


@pytest.mark.parametrize('notify', [0, 1])
@pytest.mark.parametrize(
    'properties,pdu_type',
    [
        (Properties.USE_LEGACY_ADVERTISING_PDUS | SCANNABLE, PduType.ADV_SCAN_IND),
        (
            Properties.USE_LEGACY_ADVERTISING_PDUS | SCANNABLE | CONNECTABLE,
            PduType.ADV_IND,
        ),
    ],
)
def test_legacy_pdu_scan_request_notification(iut, properties, pdu_type, notify):
    """Verify that an extended set using legacy PDUs answers SCAN_REQ with SCAN_RSP and
    raises a Scan Request Received event only when notifications are enabled, as for
    AUX_SCAN_REQ (Vol 4, Part E, 7.7.65.19; Vol 6, Part B, 4.4.2.3).
    """
    configure_extended(
        iut,
        properties,
        scan_response=b'response',
        scan_request_notification_enable=notify,
    )
    enable_extended(iut)
    iut.lt_tx(scan_req(), channel=37)
    packets = one_event(iut)
    assert [packet.kind for packet in packets] == [
        pdu_type,
        PduType.SCAN_RSP,
        pdu_type,
        pdu_type,
    ]
    response = packets[1]
    request = iut.radio.delivered[0]
    assert response.channel == 37
    assert response.start_us == request.end_us + LL_IFS_US
    assert response.pdu[2:8] == bytes(IUT_ADDRESS)
    assert response.pdu[8:] == b'response'
    if notify:
        iut.ut_rx(
            hci.HCI_LE_Scan_Request_Received_Event,
            advertising_handle=0,
            scanner_address=PEER,
        )
    iut.ut_rx_q_is_empty()


@pytest.mark.parametrize('legacy', [True, False], ids=['legacy', 'extended'])
@pytest.mark.parametrize('action', ['disable', 'restart', 'reuse-handle', 'reset'])
def test_scan_request_for_a_released_advertising_set(iut, legacy, action):
    """Verify the lifetime of SCAN_REQ and AUX_SCAN_REQ notifications across advertising
    disable and Controller reset (Vol 4, Part E, 7.3.2, 7.8.56, 7.7.65.19).
    """
    properties = (
        SCANNABLE | Properties.USE_LEGACY_ADVERTISING_PDUS if legacy else SCANNABLE
    )
    configure_extended(
        iut, properties, scan_response=b'old', scan_request_notification_enable=1
    )
    enable_extended(iut)
    iut.lt_tx(scan_req())
    event = iut.link.advance_to_us(iut.now_us + 1)
    with iut.pause_radio(event, 'receive'):
        assert iut.lt_rx_all()
        if action == 'reset':
            iut.ut(hci.HCI_Reset_Command())
            iut.ut(hci.HCI_Set_Event_Mask_Command(b'\xff' * 8))
            iut.ut(hci.HCI_LE_Set_Event_Mask_Command(b'\xff' * 8))
        else:
            enable_extended(iut, on=0)
            if action == 'reuse-handle':
                iut.ut(hci.HCI_LE_Remove_Advertising_Set_Command(0))
        if action in ('reuse-handle', 'reset'):
            iut.ut(
                extended_parameters(
                    properties=properties, scan_request_notification_enable=1
                )
            )
        iut.ut(
            hci.HCI_LE_Set_Extended_Scan_Response_Data_Command(
                0, Operation.COMPLETE_DATA, 0, b'new'
            )
        )
        if action != 'disable':
            enable_extended(iut, max_events=1)
    iut.lt_script_is_consumed()
    iut.lt_rx_q_is_empty()
    iut.ut_rx_q_is_empty()

    if action == 'disable':
        enable_extended(iut, max_events=1)
    iut.lt_tx(scan_req())
    packets = one_event(iut)
    if legacy:
        (response,) = [packet for packet in packets if packet.kind == PduType.SCAN_RSP]
        assert response.pdu[8:] == b'new'
    else:
        _, auxiliary = split_primary_auxiliary(packets)
        advertisement, response = auxiliary
        assert advertisement.ext.mode == AdvertisingMode.SCANNABLE
        assert response.ext.data == b'new'
    iut.ut_rx(
        hci.HCI_LE_Scan_Request_Received_Event,
        advertising_handle=0,
        scanner_address=PEER,
    )
    iut.run(1)
    iut.ut_rx(
        TERMINATED,
        status=ErrorCode.LIMIT_REACHED_ERROR,
        advertising_handle=0,
        num_completed_extended_advertising_events=1,
    )
    iut.ut_rx_q_is_empty()


@pytest.mark.parametrize('legacy', [True, False], ids=['legacy', 'extended'])
def test_reenable_preserves_scan_exchange_and_starts_new_event_count(iut, legacy):
    """An in-flight scan exchange keeps its address across a repeated enable (Vol 4,
    Part E, 7.8.52 and 7.8.56).
    """
    old, new = hci.Address('C2:00:00:00:00:01'), OTHER
    properties = SCANNABLE | (Properties.USE_LEGACY_ADVERTISING_PDUS if legacy else 0)
    configure_extended(
        iut,
        properties,
        scan_response=b'rsp',
        own_address_type=hci.OwnAddressType.RANDOM,
        scan_request_notification_enable=1,
    )
    iut.ut(hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(0, old))
    enable_extended(iut)
    iut.lt_tx(scan_req(advertiser=old))
    with iut.pause_radio(iut.link.advance_to_us(iut.now_us + 1), 'receive'):
        iut.ut(hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(0, new))
        enable_extended(iut, max_events=1)
        anchor = iut.link.advertisers[0].next_us
        random_state = iut.link.random.getstate()
    assert iut.link.advertisers[0].next_us == anchor
    assert iut.link.random.getstate() == random_state
    for address in (old, new):
        if address == new:
            iut.lt_tx(scan_req(advertiser=new))
            iut.run(1)
        packets = iut.lt_rx_all()
        if legacy:
            (response,) = [
                packet for packet in packets if packet.kind == PduType.SCAN_RSP
            ]
            assert response.pdu[2:] == bytes(address) + b'rsp'
        else:
            _, (_, response) = split_primary_auxiliary(packets)
            assert (
                response.ext.address == bytes(address) and response.ext.data == b'rsp'
            )
        iut.ut_rx(hci.HCI_LE_Scan_Request_Received_Event, scanner_address=PEER)
    iut.run(1)
    iut.ut_rx(
        TERMINATED,
        status=ErrorCode.LIMIT_REACHED_ERROR,
        num_completed_extended_advertising_events=1,
    )
    iut.ut_rx_q_is_empty()


# ---------------------------------------------------------------------------
# Scannable (4.4.2.5.2): AUX_SCAN_REQ / AUX_SCAN_RSP
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('notify', [0, 1])
def test_aux_scan_request_answered_with_scan_response(iut, notify):
    """Verify that a scannable extended set carries no AdvData in its AUX_ADV_IND,
    answers an AUX_SCAN_REQ with an AUX_SCAN_RSP on the same channel one T_IFS later
    carrying the IUT address and scan-response data, and raises a Scan Request Received
    event only when notifications are enabled (Vol 6, Part B, 4.4.2.5.2; Vol 4, Part E,
    7.7.70).
    """
    configure_extended(
        iut,
        SCANNABLE,
        scan_response=b'response',
        scan_request_notification_enable=notify,
    )
    enable_extended(iut)
    iut.lt_tx(scan_req(), phy=Phy.LE_1M)
    primary, auxiliary = split_primary_auxiliary(one_event(iut))
    aux_adv, response = auxiliary
    request = iut.radio.delivered[0]
    # AUX_ADV_IND of a scannable set carries no AdvData.
    assert aux_adv.ext.mode == AdvertisingMode.SCANNABLE and aux_adv.ext.data == b''
    assert response.channel == aux_adv.channel
    assert response.start_us == request.end_us + LL_IFS_US
    assert response.ext.address == bytes(IUT_ADDRESS)
    assert response.ext.data == b'response'
    if notify:
        iut.ut_rx(
            hci.HCI_LE_Scan_Request_Received_Event,
            advertising_handle=0,
            scanner_address=PEER,
        )
    iut.ut_rx_q_is_empty()


def test_disabling_during_scan_response_stops_the_auxiliary_chain(iut, monkeypatch):
    """Verify that an extended scan response stops at the next PDU boundary when the
    Host disables the set (Vol 4, Part E, 7.8.56).
    """
    configure_extended(iut, SCANNABLE, scan_request_notification_enable=1)
    set_data = hci.HCI_LE_Set_Extended_Scan_Response_Data_Command
    iut.ut(set_data(0, Operation.FIRST_FRAGMENT, 0, b'a' * 150))
    iut.ut(set_data(0, Operation.LAST_FRAGMENT, 0, b'b' * 150))
    enable_extended(iut)
    transmit = iut.radio.transmit

    async def disable_after_response(*args, **kwargs):
        end = await transmit(*args, **kwargs)
        packet = iut.radio.sent[-1]
        if (
            packet.channel not in (37, 38, 39)
            and packet.ext.data
            and packet.ext.aux_ptr
        ):
            iut.controller.on_packet(
                bytes(
                    hci.HCI_LE_Set_Extended_Advertising_Enable_Command(0, [0], [0], [0])
                )
            )
        return end

    monkeypatch.setattr(iut.radio, 'transmit', disable_after_response)
    iut.lt_tx(scan_req())
    _, auxiliary = split_primary_auxiliary(one_event(iut))
    advertisement, response = auxiliary
    assert advertisement.ext.mode == AdvertisingMode.SCANNABLE
    assert response.ext.aux_ptr is not None
    assert (b'a' * 150 + b'b' * 150).startswith(response.ext.data)
    iut.ut_rx(
        hci.HCI_LE_Scan_Request_Received_Event,
        advertising_handle=0,
        scanner_address=PEER,
    )
    (complete,) = iut.events
    assert isinstance(complete, hci.HCI_Command_Complete_Event)
    assert complete.return_parameters.status == ErrorCode.SUCCESS


def test_aux_scan_request_for_other_advertiser_is_ignored(iut):
    """An AUX_SCAN_REQ for another advertiser draws no response (Vol 6, Part B,
    4.4.2.5.2).
    """
    configure_extended(iut, SCANNABLE, scan_response=b'response')
    enable_extended(iut)
    iut.lt_tx(scan_req(advertiser=OTHER))
    _, auxiliary = split_primary_auxiliary(one_event(iut))
    assert len(auxiliary) == 1


@pytest.mark.parametrize('listed', [False, True])
def test_aux_scan_request_filter_policy(iut, listed):
    """AUX_SCAN_REQ filtering follows the advertising filter policy (Vol 4, Part E,
    7.8.53).
    """
    if listed:
        iut.ut(
            hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(PEER.address_type, PEER)
        )
    configure_extended(iut, SCANNABLE, scan_response=b'r', advertising_filter_policy=1)
    enable_extended(iut)
    iut.lt_tx(scan_req())
    _, auxiliary = split_primary_auxiliary(one_event(iut))
    assert len(auxiliary) == (2 if listed else 1)


def test_scannable_enable_requires_scan_response_data(iut):
    """Enabling a scannable set without scan-response data is disallowed (Vol 4, Part E,
    7.8.56).
    """
    configure_extended(iut, SCANNABLE)
    enable_extended(iut, status=ErrorCode.COMMAND_DISALLOWED_ERROR)


# ---------------------------------------------------------------------------
# Connectable (4.4.2.7): AUX_CONNECT_REQ / AUX_CONNECT_RSP
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('secondary_phy', list(Phy))
def test_aux_connect_request_creates_connection(iut, secondary_phy):
    """Verify that a connectable extended set answers an AUX_CONNECT_REQ with an
    AUX_CONNECT_RSP one T_IFS later carrying the IUT and peer addresses, forms a
    Peripheral connection on the secondary PHY using CSA #2, and reports Connection
    Complete, a Channel Selection Algorithm event and Advertising Set Terminated (Vol 6,
    Part B, 4.4.2.7, 4.5.8; Vol 4, Part E, 7.7.65.10, 7.7.65.20, 7.7.65.18).
    """
    configure_extended(
        iut, CONNECTABLE, data=b'c', secondary_advertising_phy=secondary_phy
    )
    enable_extended(iut)
    iut.lt_tx(connect_ind(), phy=secondary_phy)
    _, auxiliary = split_primary_auxiliary(one_event(iut))
    aux_adv, response = auxiliary
    request = iut.radio.delivered[0]
    assert response.kind == PduType.AUX_CONNECT_RSP
    assert response.start_us == request.end_us + LL_IFS_US
    assert response.ext.address == bytes(IUT_ADDRESS)
    assert response.ext.target == bytes(PEER)
    event = iut.ut_rx(CONNECTED, status=0, role=hci.Role.PERIPHERAL, peer_address=PEER)
    # Extended advertising connections always use CSA #2 (4.5.8).
    iut.ut_rx(
        hci.HCI_LE_Channel_Selection_Algorithm_Event,
        connection_handle=event.connection_handle,
        channel_selection_algorithm=1,
    )
    iut.ut_rx(
        TERMINATED,
        status=0,
        advertising_handle=0,
        connection_handle=event.connection_handle,
        num_completed_extended_advertising_events=1,
    )
    iut.ut_rx_q_is_empty()
    (connection,) = iut.link.connections.values()
    assert connection.tx_phy == connection.rx_phy == secondary_phy
    assert connection.parameters.interval == CONNECT_PARAMETERS.interval


@pytest.mark.parametrize('phase', ['request-rx', 'response-tx'])
@pytest.mark.parametrize(
    'action', ['disable', 'reenable', 'restart', 'reuse-handle', 'reset']
)
def test_host_command_during_aux_connection_exchange(iut, phase, action):
    """An AUX_CONNECT_RSP creates the Peripheral connection (Vol 6, Part B, 4.5)."""
    configure_extended(iut, CONNECTABLE, primary_advertising_channel_map=1)
    enable_extended(iut)
    iut.lt_tx(connect_ind())
    method, occurrence = ('receive', 1) if phase == 'request-rx' else ('transmit', 3)
    with iut.pause_radio(
        iut.link.advance_to_us(iut.now_us + 1), method, occurrence=occurrence
    ):
        if action == 'reset':
            iut.ut(hci.HCI_Reset_Command())
            iut.ut(hci.HCI_Set_Event_Mask_Command(b'\xff' * 8))
            iut.ut(hci.HCI_LE_Set_Event_Mask_Command(b'\xff' * 8))
        elif action == 'reenable':
            enable_extended(iut)
        else:
            enable_extended(iut, on=0)
            if action == 'reuse-handle':
                iut.ut(hci.HCI_LE_Remove_Advertising_Set_Command(0))
                configure_extended(iut, CONNECTABLE)
            if action != 'disable':
                enable_extended(iut)

    responses = [
        packet for packet in iut.lt_rx_all() if packet.kind == PduType.AUX_CONNECT_RSP
    ]
    sent = (phase == 'response-tx' and action != 'reset') or action == 'reenable'
    assert len(responses) == int(sent)
    assert bool(iut.link.connections) == sent
    assert iut.ll.advertising.any_enabled() == (action in ('restart', 'reuse-handle'))
    if sent:
        assert responses[0].ext.target == bytes(PEER)
    if sent:
        handle = iut.ut_rx(
            CONNECTED, status=0, role=hci.Role.PERIPHERAL, peer_address=PEER
        ).connection_handle
        assert handle in iut.link.connections
        iut.ut_rx(
            hci.HCI_LE_Channel_Selection_Algorithm_Event, connection_handle=handle
        )
        if action == 'reenable':
            iut.ut_rx(
                TERMINATED,
                status=0,
                connection_handle=handle,
                advertising_handle=0,
                num_completed_extended_advertising_events=0,
            )
    iut.ut_rx_q_is_empty()


def test_connectable_data_must_fit_one_pdu(iut):
    """Connectable set data larger than one PDU is rejected (Vol 4, Part E, 7.8.54)."""
    iut.ut(extended_parameters(properties=CONNECTABLE))
    iut.ut(
        hci.HCI_LE_Set_Extended_Advertising_Data_Command(
            0, Operation.COMPLETE_DATA, 0, bytes(250)
        ),
        ErrorCode.PACKET_TOO_LONG_ERROR,
    )


@pytest.mark.parametrize('initiator', [PEER, OTHER])
def test_directed_connectable_accepts_only_target(iut, initiator):
    """A directed connectable set connects only to its target (Vol 6, Part B,
    4.4.2.7).
    """
    configure_extended(iut, CONNECTABLE | DIRECTED)
    enable_extended(iut)
    _, (aux,) = split_primary_auxiliary(one_event(iut)[:4])
    assert aux.ext.target == bytes(PEER)
    iut.radio.script.clear()
    iut.lt_tx(connect_ind(initiator=initiator))
    iut.run(INTERVAL_US + 10_001)
    assert bool(iut.link.connections) == (initiator == PEER)


def test_connect_request_with_malformed_parameters_is_ignored(iut):
    """An AUX_CONNECT_REQ with truncated LLData is ignored (Vol 6, Part B, 2.3.3.1,
    4.4.2.7).
    """
    configure_extended(iut, CONNECTABLE)
    enable_extended(iut)
    iut.lt_tx(connect_ind(parameters=CONNECT_PARAMETERS.encode()[:-1]))
    _, auxiliary = split_primary_auxiliary(one_event(iut))
    assert len(auxiliary) == 1 and not iut.link.connections


# ---------------------------------------------------------------------------
# Lifetime: duration, max events, disable, remove (7.8.56-7.8.60)
# ---------------------------------------------------------------------------
def test_duration_expiry_terminates_with_timeout(iut):
    """An advertising duration expiry terminates the set with a timeout (Vol 6, Part B,
    4.4.2.6; Vol 4, Part E, 7.8.56).
    """
    configure_extended(iut)
    enable_extended(iut, duration=30)  # 300 ms
    iut.run(310_000)
    event = iut.ut_rx(TERMINATED, status=ErrorCode.ADVERTISING_TIMEOUT_ERROR)
    assert event.num_completed_extended_advertising_events >= 2
    iut.ut_rx_q_is_empty()
    iut.lt_rx_all()
    iut.run(INTERVAL_US * 3)
    iut.lt_rx_q_is_empty()


def test_max_events_terminates_with_limit_reached(iut):
    """A max-events limit terminates the set after exactly that many events (Vol 6, Part
    B, 4.4.2.6; Vol 4, Part E, 7.8.56).
    """
    configure_extended(iut)
    enable_extended(iut, max_events=3)
    iut.run(10 * INTERVAL_US)
    iut.ut_rx(
        TERMINATED,
        status=ErrorCode.LIMIT_REACHED_ERROR,
        num_completed_extended_advertising_events=3,
    )
    primary, _ = split_primary_auxiliary(iut.lt_rx_all())
    assert len(primary) == 3 * 3


def test_multiple_sets_advertise_independently(iut):
    """Two enabled sets advertise their own data independently (Vol 6, Part B,
    4.4.2.2.2; Vol 4, Part E, 7.8.56).
    """
    configure_extended(iut, data=b'zero', handle=0)
    configure_extended(iut, data=b'one', handle=1, advertising_sid=6)
    iut.ut(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0, 1], [0, 0], [0, 0])
    )
    iut.run(3 * INTERVAL_US)
    _, auxiliary = split_primary_auxiliary(iut.lt_rx_all())
    assert {packet.ext.data for packet in auxiliary} == {b'zero', b'one'}


def test_disable_all_sets(iut):
    """Disabling with an empty handle list stops every set (Vol 4, Part E, 7.8.56)."""
    configure_extended(iut, handle=0)
    configure_extended(iut, handle=1)
    iut.ut(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0, 1], [0, 0], [0, 0])
    )
    iut.ut(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(0, [], [], []))
    assert not iut.ll.advertising.any_enabled()


def test_enable_unknown_set_changes_nothing(iut):
    """Enabling a batch that names an unknown set changes nothing (Vol 4, Part E,
    7.8.56).
    """
    configure_extended(iut, handle=0)
    iut.ut(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0, 9], [0, 0], [0, 0]),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    assert not iut.ll.advertising.any_enabled()


def test_remove_and_clear(iut):
    """Verify that Remove Advertising Set and Clear Advertising Sets are disallowed
    while a set is enabled, succeed once it is disabled, that removing a nonexistent set
    reports Unknown Advertising Identifier, and that Clear removes all sets (Vol 4, Part
    E, 7.8.59, 7.8.60).
    """
    configure_extended(iut, handle=3)
    enable_extended(iut, handle=3)
    iut.ut(
        hci.HCI_LE_Remove_Advertising_Set_Command(3), ErrorCode.COMMAND_DISALLOWED_ERROR
    )
    iut.ut(
        hci.HCI_LE_Clear_Advertising_Sets_Command(), ErrorCode.COMMAND_DISALLOWED_ERROR
    )
    enable_extended(iut, handle=3, on=0)
    iut.ut(hci.HCI_LE_Remove_Advertising_Set_Command(3))
    iut.ut(
        hci.HCI_LE_Remove_Advertising_Set_Command(3),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    configure_extended(iut, handle=4)
    iut.ut(hci.HCI_LE_Clear_Advertising_Sets_Command())
    assert not iut.link.advertisers


def test_set_capacity(iut):
    """The controller enforces its advertising-set capacity (Vol 4, Part E, 7.8.57,
    7.8.58).
    """
    count = iut.ut(
        hci.HCI_LE_Read_Number_Of_Supported_Advertising_Sets_Command()
    ).num_supported_advertising_sets
    for handle in range(count):
        iut.ut(extended_parameters(handle))
    iut.ut(
        extended_parameters(count),
        ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR,
    )
    length = iut.ut(
        hci.HCI_LE_Read_Maximum_Advertising_Data_Length_Command()
    ).max_advertising_data_length
    assert length >= 1650


def test_set_random_address(iut):
    """Verify that Set Advertising Set Random Address applies the address to a set's
    AUX_ADV_IND with the random flag, is disallowed while the set is enabled, and
    reports Unknown Advertising Identifier for an unknown set (Vol 4, Part E, 7.8.52).
    """
    random = hci.Address('C2:00:00:00:00:01', hci.AddressType.RANDOM_DEVICE)
    configure_extended(
        iut, CONNECTABLE, data=b'r', own_address_type=hci.OwnAddressType.RANDOM
    )
    iut.ut(hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(0, random))
    enable_extended(iut)
    _, (aux,) = split_primary_auxiliary(one_event(iut))
    assert aux.ext.address == bytes(random) and aux.ext.random_address
    iut.ut(
        hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(0, random),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    iut.ut(
        hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(9, random),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )


@pytest.mark.parametrize(
    'changes,status',
    [
        (
            dict(primary_advertising_channel_map=0),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            dict(
                primary_advertising_interval_min=0x20,
                primary_advertising_interval_max=0x10,
            ),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        # LE 2M cannot carry primary advertising: reported as unsupported.
        (
            dict(primary_advertising_phy=Phy.LE_2M),
            ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
        ),
        (dict(advertising_sid=16), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (dict(advertising_handle=0xF0), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (
            dict(advertising_event_properties=CONNECTABLE | SCANNABLE),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
    ],
)
def test_parameter_validation(iut, changes, status):
    """Set Extended Advertising Parameters rejects invalid and unsupported fields (Vol
    4, Part E, 7.8.53).
    """
    iut.ut(extended_parameters(**changes), status)


def test_parameters_disallowed_while_enabled(iut):
    """Set Extended Advertising Parameters is disallowed while enabled (Vol 4, Part E,
    7.8.53).
    """
    configure_extended(iut)
    enable_extended(iut)
    iut.ut(extended_parameters(), ErrorCode.COMMAND_DISALLOWED_ERROR)


def test_data_fragment_sequence_rules(iut):
    """Verify that an intermediate fragment without a preceding first fragment is
    disallowed, that a first/intermediate/last sequence assembles the data, that data
    for an unknown set reports Unknown Advertising Identifier, and that an invalid
    operation is rejected (Vol 4, Part E, 7.8.54).
    """
    iut.ut(extended_parameters())
    command = hci.HCI_LE_Set_Extended_Advertising_Data_Command
    # 7.8.54 leaves an orphaned continuation's status open; it never joins data.
    iut.ut(
        command(0, Operation.INTERMEDIATE_FRAGMENT, 0, b'a'),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    iut.ut(command(0, Operation.FIRST_FRAGMENT, 0, b'a'))
    iut.ut(command(0, Operation.INTERMEDIATE_FRAGMENT, 0, b'b'))
    iut.ut(command(0, Operation.LAST_FRAGMENT, 0, b'c'))
    assert bytes(iut.link.advertisers[0].data) == b'abc'
    iut.ut(
        command(9, Operation.COMPLETE_DATA, 0, b''),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    iut.ut(command(0, 5, 0, b''), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR)


def test_extended_report_of_own_event_round_trips(iut):
    """The transmitted PDUs decode with the same codec the scanner uses (Vol 6, Part B,
    2.3.4).
    """
    configure_extended(iut, data=b'roundtrip')
    enable_extended(iut)
    _, (aux,) = split_primary_auxiliary(one_event(iut))
    assert ExtendedPdu.decode(aux.pdu).encode() == aux.pdu
