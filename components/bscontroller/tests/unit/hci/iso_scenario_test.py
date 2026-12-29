# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BIG command lifetimes and ISO flow across the real H4 boundary."""

import pytest

from bscontroller import hci
from bscontroller.config import ControllerConfig
from bscontroller.linklayer import LL_SCA_50_PPM, ControlOpcode
from bscontroller.linklayer.advertising_pdu import ExtendedPdu, SyncInfo
from bscontroller.linklayer.api import CisEstablished
from bscontroller.linklayer.bis import BisCipher, group_session_key
from bscontroller.linklayer.channel_selection import isochronous_channels
from bscontroller.linklayer.cig import Setup
from bscontroller.linklayer.cis import (
    CIS_NPI,
    CisDirection,
    CisEvent,
    CisEventParameters,
)
from bscontroller.linklayer.cis_parameters import CisRequest, CisWindow
from bscontroller.linklayer.discovery import PeriodicSync
from bscontroller.linklayer.features import LeFeatureMask
from bscontroller.linklayer.isoal import IsoalParameters, IsoSdu, IsoStatus
from bscontroller.linklayer.pawr import acad_structures
from bscontroller.radio.base import Phy, Received
from tests.hci_commands import extended_parameters
from tests.support import LE_EVENT_MASK_V1
from tests.unit.hci.harness import PEERS, ErrorCode
from tests.unit.helpers import bis_info
from tests.unit.linklayer.air.harness import Air


def create_big(**changes):
    values = dict(
        big_handle=0,
        advertising_handle=0,
        num_bis=1,
        sdu_interval=10000,
        iso_interval=8,
        nse=2,
        max_sdu=32,
        max_pdu=32,
        phy=1,
        packing=0,
        framing=0,
        bn=1,
        irc=2,
        pto=0,
        encryption=0,
        broadcast_code=bytes(16),
    )
    return hci.HCI_LE_Create_BIG_Test_Command(**(values | changes))


def advertising(host, handle=0):
    host.cmd(extended_parameters(advertising_handle=handle))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(handle, 16, 16, 0))


def advance(host, target):
    host.loop.run_until_complete(host.link.advance_to_us(target))
    host._drain()


def establish(host, **changes):
    advertising(host)
    host.cmd_status(create_big(**changes))
    advance(host, 10000)
    event = host.ut_rx(hci.HCI_LE_Create_BIG_Complete_Event, status=0)
    return event.connection_handle[0]


def setup_path(host, handle, direction=0):
    return host.cmd(
        hci.HCI_LE_Setup_ISO_Data_Path_Command(
            handle, direction, 0, hci.CodingFormat(hci.CodecID.TRANSPARENT), 0, b''
        )
    )


def transmit_control(connection):
    packet = connection.event.queue.popleft()
    connection.llcp.sent(
        packet.payload,
        length=len(packet.payload),
        first=True,
        procedure=packet.procedure,
    )
    return packet


@pytest.mark.parametrize(
    'changes,status',
    [
        ({'big_handle': 0xF0}, 0x11),
        ({'num_bis': 0}, 0x11),
        ({'iso_interval': 3}, 0x11),
        ({'nse': 0}, 0x11),
        ({'bn': 0}, 0x11),
        ({'irc': 0}, 0x11),
        ({'framing': 2}, 0x11),
        ({'phy': 3}, 0x11),
        ({'encryption': 2}, 0x11),
        ({'pto': 16}, 0x11),
        ({'max_pdu': 252}, 0x11),
    ],
)
def test_create_big_test_rejects_invalid_configuration_atomically(
    host, changes, status
):
    """Create BIG Test rejects invalid inputs before reserving any resources."""
    advertising(host)
    host.cmd_status(create_big(**changes), status)
    assert not host.link.roles.broadcast.groups and not host.link.roles.iso.streams
    host.cmd_status(create_big())


def test_big_create_complete_and_hci_fragment_credits(configured):
    """A fragmented Host SDU is transmitted once and returns packet credits."""
    host = configured(ControllerConfig(iso_packet_count=1, iso_packet_length=8))
    handle = establish(host)
    setup_path(host, handle)
    host.cmd(
        hci.HCI_LE_Read_ISO_TX_Sync_Command(handle), ErrorCode.COMMAND_DISALLOWED_ERROR
    )
    host.send(
        hci.HCI_IsoDataPacket(
            handle,
            7,
            b'abc',
            0,
            packet_sequence_number=42,
            iso_sdu_length=6,
            packet_status_flag=0,
        )
    )
    host.ut_rx(
        hci.HCI_Number_Of_Completed_Packets_Event,
        connection_handles=[handle],
        num_completed_packets=[1],
    )
    host.send(hci.HCI_IsoDataPacket(handle, 3, b'def', 3))
    host.ut_rx_q_is_empty()
    advance(host, 20000)
    host.ut_rx(
        hci.HCI_Number_Of_Completed_Packets_Event,
        connection_handles=[handle],
        num_completed_packets=[1],
    )
    packets = host.radio.sent[-2:]
    assert [p.pdu for p in packets] == [b'\x00\x06abcdef'] * 2
    assert packets[1].start_us - packets[0].start_us == 486
    sync = host.cmd(hci.HCI_LE_Read_ISO_TX_Sync_Command(handle))
    assert sync.packet_sequence_number == 42
    assert sync.tx_time_stamp == packets[0].start_us
    assert sync.time_offset == 0


def test_bis_handles_share_iso_buffers_independently_of_acl(configured, caplog):
    """ACL and ISO each have one buffer shared across handles (Vol 4, Part E, 4.1.1)."""
    host = configured(
        ControllerConfig(iso_packet_count=1, iso_packet_length=8, acl_packet_count=1)
    )
    advertising(host)
    host.cmd_status(create_big(num_bis=2))
    advance(host, 10000)
    first, second = host.ut_rx(hci.HCI_LE_Create_BIG_Complete_Event).connection_handle
    setup_path(host, first)
    setup_path(host, second)

    def send(handle, sequence, timestamp=None):
        host.send(
            hci.HCI_IsoDataPacket(
                handle,
                5 if timestamp is None else 9,
                b'x',
                2,
                time_stamp=timestamp,
                packet_sequence_number=sequence,
                iso_sdu_length=1,
                packet_status_flag=0,
            )
        )

    send(0x0EFF, 1)
    assert 'No active ISO data handle 0x0EFF' in caplog.text
    send(first, 2, host.link.now_us)
    assert (
        f'ISO handle 0x{first:04X}: dropping 9-octet packet (maximum 8)' in caplog.text
    )
    send(first, 3)
    send(second, 4)
    assert f'ISO handle 0x{second:04X}' in caplog.text
    assert 'HCI buffer limit 1 reached' in caplog.text
    host.ut_rx_q_is_empty()

    acl = host.connection()
    host.acl(acl.handle, hci.HCI_ACL_PB_FIRST_NON_FLUSHABLE, b'acl')
    assert [fragment.payload for fragment in acl.event.queue] == [b'acl']
    host.in_loop(acl.complete, ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR)
    host.ut_rx(hci.HCI_Disconnection_Complete_Event, connection_handle=acl.handle)
    advance(host, 20000)
    host.ut_rx(
        hci.HCI_Number_Of_Completed_Packets_Event,
        connection_handles=[first],
        num_completed_packets=[1],
    )
    assert (
        host.cmd(hci.HCI_LE_Read_ISO_TX_Sync_Command(first)).packet_sequence_number == 3
    )
    host.cmd(
        hci.HCI_LE_Read_ISO_TX_Sync_Command(second), ErrorCode.COMMAND_DISALLOWED_ERROR
    )
    send(second, 5)
    advance(host, 30000)
    host.ut_rx(
        hci.HCI_Number_Of_Completed_Packets_Event,
        connection_handles=[second],
        num_completed_packets=[1],
    )
    assert (
        host.cmd(hci.HCI_LE_Read_ISO_TX_Sync_Command(second)).packet_sequence_number
        == 5
    )
    host.ut_rx_q_is_empty()


@pytest.mark.parametrize(
    'changes',
    [
        {'max_sdu': 33, 'max_pdu': 32},
        {'framing': 1, 'max_sdu': 32, 'max_pdu': 6},
        {
            'framing': 1,
            'max_sdu': 1,
            'max_pdu': 32,
            'sdu_interval': 1000000,
            'iso_interval': 3200,
            'nse': 31,
            'irc': 1,
            'pto': 15,
        },
    ],
)
def test_big_test_rejects_incompatible_in_range_isoal_geometry(host, changes):
    """Valid individual ranges do not make an impossible ISOAL stream valid."""
    advertising(host)
    host.cmd_status(create_big(**changes), 0x12)
    assert not host.link.roles.broadcast.groups and not host.link.roles.iso.streams


def test_bis_and_acl_share_the_controller_handle_namespace(host):
    """Creating an ACL after a BIG cannot reuse the BIS connection handle."""
    handle = establish(host)
    assert host.connection().handle != handle


def test_big_capacity_reset_and_advertising_set_removal(configured):
    """BIG resources have explicit capacity and survive independent PA disable."""
    host = configured(ControllerConfig(max_bigs=1, max_bis=1))
    establish(host)
    advertising(host, 1)
    host.cmd_status(create_big(big_handle=1, advertising_handle=1), 0x0D)
    host.cmd(hci.HCI_LE_Remove_Advertising_Set_Command(0), 0x0C)
    host.cmd(hci.HCI_Reset_Command())
    assert not host.link.roles.broadcast.groups and not host.link.roles.iso.streams


def test_iso_test_mode_and_data_path_are_mutually_exclusive(host):
    """The Host cannot combine a data path with ISO-generated test SDUs."""
    handle = establish(host)
    host.cmd(hci.HCI_LE_ISO_Transmit_Test_Command(handle, 2))
    host.cmd(
        hci.HCI_LE_Setup_ISO_Data_Path_Command(
            handle, 0, 0, hci.CodingFormat(hci.CodecID.TRANSPARENT), 0, b''
        ),
        0x0C,
    )
    advance(host, 20000)
    assert host.radio.sent[-1].pdu[2:6] == (1).to_bytes(4, 'little')
    assert len(host.radio.sent[-1].pdu) == 34
    host.cmd(hci.HCI_LE_ISO_Test_End_Command(handle))
    setup_path(host, handle)
    host.cmd(hci.HCI_LE_ISO_Transmit_Test_Command(handle, 0), 0x0C)
    host.cmd(hci.HCI_LE_ISO_Receive_Test_Command(handle, 0), 0x11)


@pytest.mark.parametrize('packet_length', [5, 12, 251])
def test_iso_output_fragmentation_respects_buffer_length_and_status(
    configured, packet_length
):
    """Controller-to-Host ISO fragments fit small and ordinary HCI buffers."""
    host = configured(ControllerConfig(iso_packet_length=packet_length))
    sdu = IsoSdu(17, bytes(range(32)), 0x12345678, IsoStatus.POSSIBLY_INVALID)
    host.notify('on_iso_received', 3, sdu)
    packets = host.events
    assert all(
        isinstance(packet, hci.HCI_IsoDataPacket)
        and packet.data_total_length <= packet_length
        for packet in packets
    )
    assert b''.join(p.iso_sdu_fragment for p in packets) == sdu.data
    assert packets[0].packet_sequence_number == 17
    assert packets[0].packet_status_flag == 1
    assert packets[0].pb_flag == (2 if len(packets) == 1 else 0)
    assert packets[-1].pb_flag == (2 if len(packets) == 1 else 3)


def test_invalid_iso_headers_are_discarded_and_the_host_goes_on(host, caplog):
    """Discard an ISO frame with invalid fragment metadata (Vol 4, Part E, 5.4.5)."""
    for flags, data in (
        (0x00, b'abc'),
        (0x60, b'ab'),
        (0x60, bytes(6)),
        (0x50, bytes(4)),
    ):
        packet = bytes((hci.HCI_ISO_DATA_PACKET, 1, flags, len(data), 0)) + data
        host.in_loop(host.controller.on_packet, packet)
    host.cmd(hci.HCI_Reset_Command())
    assert caplog.text.count('ISO handle 0x0001: truncated SDU info') == 2
    assert caplog.text.count('ISO handle 0x0001: truncated timestamp') == 1
    assert caplog.text.count('ISO handle 0x0001: timestamp with PB=1') == 1


def test_iso_handle_has_independent_input_and_output_test_modes(host):
    """One ISO handle can own two independently configured directions."""
    handle = 5
    iso = host.link.roles.iso
    iso.add(handle, True, IsoalParameters(False, 1, 32, 32, 10000, 10000))
    iso.add(handle, False, IsoalParameters(False, 8, 32, 32, 10000, 10000))
    host.cmd(hci.HCI_LE_ISO_Transmit_Test_Command(handle, 1))
    setup_path(host, handle, 1)
    host.cmd(hci.HCI_LE_ISO_Read_Test_Counters_Command(handle), 0x11)
    host.cmd(hci.HCI_LE_Remove_ISO_Data_Path_Command(handle, 2))
    host.cmd(hci.HCI_LE_ISO_Receive_Test_Command(handle, 2))
    host.cmd(hci.HCI_LE_ISO_Read_Test_Counters_Command(handle))
    host.cmd(hci.HCI_LE_ISO_Test_End_Command(handle))
    host.cmd(hci.HCI_LE_ISO_Test_End_Command(handle), 0x11)
    setup_path(host, handle, 0)
    setup_path(host, handle, 1)
    iso.release(handle)
    assert not iso.contains(handle)


def configure_cig(host, *sdu_sizes):
    count = len(sdu_sizes)
    tx, rx = zip(*sdu_sizes)
    return host.cmd(
        hci.HCI_LE_Set_CIG_Parameters_Command(
            cig_id=1,
            sdu_interval_c_to_p=10_000,
            sdu_interval_p_to_c=10_000,
            worst_case_sca=0,
            packing=0,
            framing=0,
            max_transport_latency_c_to_p=40,
            max_transport_latency_p_to_c=40,
            cis_id=list(range(1, count + 1)),
            max_sdu_c_to_p=tx,
            max_sdu_p_to_c=rx,
            phy_c_to_p=[1] * count,
            phy_p_to_c=[1] * count,
            rtn_c_to_p=[0] * count,
            rtn_p_to_c=[0] * count,
        )
    ).connection_handle


@pytest.mark.parametrize(
    'established',
    [hci.HCI_LE_CIS_Established_Event, hci.HCI_LE_CIS_Established_V2_Event, None],
)
def test_early_iso_fragments_are_credited_after_cis_established(
    configured, established
):
    """Report early HCI fragments only after the Host receives CIS Established."""
    host = configured(ControllerConfig(iso_packet_count=4))
    (handle,) = configure_cig(host, (32, 32))
    setup_path(host, handle)
    mask = 1 << (established.subevent_code - 1) if established else 0
    host.cmd(hci.HCI_LE_Set_Event_Mask_Command(mask.to_bytes(8, 'little')))
    host.send(
        hci.HCI_IsoDataPacket(
            handle,
            5,
            b'a',
            0,
            packet_sequence_number=7,
            iso_sdu_length=2,
            packet_status_flag=0,
        )
    )
    host.send(hci.HCI_IsoDataPacket(handle, 1, b'b', 3))
    host.ut_rx_q_is_empty()
    path = host.link.roles.iso.get_stream(handle, True)
    assert (
        not path.queue
        and handle not in host.controller.le_procedures.iso_events.iso_assemblies
    )
    host.notify('on_cis_established', CisEstablished(handle), ErrorCode.SUCCESS)
    if established:
        host.ut_rx(established, connection_handle=handle, status=0)
        host.ut_rx(
            hci.HCI_Number_Of_Completed_Packets_Event,
            connection_handles=[handle],
            num_completed_packets=[2],
        )
    host.ut_rx_q_is_empty()


def test_iso_path_removal_discards_partial_sdu(configured):
    """A reinstalled HCI data path cannot complete an SDU from the old path."""
    host = configured(ControllerConfig(iso_packet_count=1))
    handle = establish(host)
    setup_path(host, handle)
    host.send(
        hci.HCI_IsoDataPacket(
            handle,
            5,
            b'a',
            0,
            packet_sequence_number=7,
            iso_sdu_length=2,
            packet_status_flag=0,
        )
    )
    host.ut_rx(
        hci.HCI_Number_Of_Completed_Packets_Event,
        connection_handles=[handle],
        num_completed_packets=[1],
    )

    host.cmd(hci.HCI_LE_Remove_ISO_Data_Path_Command(handle, 1))
    setup_path(host, handle)
    host.send(hci.HCI_IsoDataPacket(handle, 1, b'b', 3))
    host.ut_rx(
        hci.HCI_Number_Of_Completed_Packets_Event,
        connection_handles=[handle],
        num_completed_packets=[1],
    )
    assert not host.link.roles.iso.get_stream(handle, True).queue


def test_rejected_cis_leaves_iso_buffer_available_to_other_streams(configured):
    """Flushing a packet during CIS creation releases the shared ISO buffer."""
    host = configured(ControllerConfig(iso_packet_count=1))
    host.cmd(
        hci.HCI_LE_Set_Host_Feature_Command(
            hci.LeFeature.CONNECTED_ISOCHRONOUS_STREAM, 1
        )
    )
    pending, live = configure_cig(host, (32, 32), (32, 32))
    for handle in (pending, live):
        setup_path(host, handle)
    acl = host.connection()
    acl.peer_features = LeFeatureMask.CONNECTED_ISOCHRONOUS_STREAM_PERIPHERAL
    manager = host.link.roles.cig
    host.cmd_status(hci.HCI_LE_Create_CIS_Command([pending], [acl.handle]))
    assert acl.llcp.response_deadline_us is None
    assert not acl.event.queue
    acl.llcp.start_deferred()
    transmit_control(acl)

    def send_sdu(handle):
        host.send(
            hci.HCI_IsoDataPacket(
                handle,
                5,
                b'x',
                2,
                packet_sequence_number=1,
                iso_sdu_length=1,
                packet_status_flag=0,
            )
        )

    send_sdu(pending)
    host.ut_rx_q_is_empty()
    reason = ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
    host.in_loop(
        acl.control,
        bytes([ControlOpcode.LL_REJECT_EXT_IND, ControlOpcode.LL_CIS_REQ, reason]),
    )
    host.ut_rx(
        hci.HCI_LE_CIS_Established_Event, connection_handle=pending, status=reason
    )
    host.ut_rx_q_is_empty()

    stream = manager.streams[live]
    stream.connection, stream.stage = acl, Setup.ACTIVE
    stream.event = CisEvent(
        acl,
        live,
        host.link.new_access_address(),
        acl.parameters.crc_init,
        10_000,
        stream.parameters,
        iso=manager.iso,
    )
    host.in_loop(manager._report_established, stream.event)
    host.ut_rx(hci.HCI_LE_CIS_Established_Event, connection_handle=live, status=0)
    send_sdu(live)
    assert len(manager.iso.get_stream(live, True).queue) == 1


def test_removed_cig_does_not_charge_its_credits_to_a_reused_handle(configured):
    """Removing a pending CIS frees the sole buffer for a BIS using its handle."""
    host = configured(ControllerConfig(iso_packet_count=1))
    (handle,) = configure_cig(host, (32, 32))
    setup_path(host, handle)
    packet = hci.HCI_IsoDataPacket(
        handle,
        5,
        b'x',
        2,
        packet_sequence_number=0,
        iso_sdu_length=1,
        packet_status_flag=0,
    )
    host.send(packet)
    host.cmd(hci.HCI_LE_Remove_CIG_Command(1))
    host.ut_rx_q_is_empty()
    assert establish(host) == handle
    setup_path(host, handle)
    host.send(packet)
    advance(host, 20000)
    host.ut_rx(
        hci.HCI_Number_Of_Completed_Packets_Event,
        connection_handles=[handle],
        num_completed_packets=[1],
    )
    host.ut_rx_q_is_empty()


@pytest.mark.parametrize('report_disconnect', [True, False])
def test_disconnected_cis_does_not_take_another_streams_credits(
    configured, report_disconnect, caplog
):
    """The Central retains its ISO path across disconnection (Vol 4, E, 4.3
    and 7.7.5).
    """
    host = configured(ControllerConfig(iso_packet_count=4))
    acl = host.connection()
    manager = host.link.roles.cig
    retired, live = configure_cig(host, (32, 32), (32, 32))
    for handle in (retired, live):
        stream = manager.streams[handle]
        stream.connection = acl
        stream.stage = Setup.ACTIVE
        stream.event = CisEvent(
            acl,
            handle,
            host.link.new_access_address(),
            acl.parameters.crc_init,
            10_000,
            stream.parameters,
            iso=manager.iso,
        )
        stream.event.start_supervision()
        stream.event.established = True
        host.in_loop(manager._report_established, stream.event)
        host.ut_rx(hci.HCI_LE_CIS_Established_Event, connection_handle=handle, status=0)
        setup_path(host, handle)

    reason = ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR
    if not report_disconnect:
        mask = host.controller.event_mask & ~(
            1 << (hci.HCI_DISCONNECTION_COMPLETE_EVENT - 1)
        )
        host.cmd(hci.HCI_Set_Event_Mask_Command(mask.to_bytes(8, 'little')))
    host.cmd_status(hci.HCI_Disconnect_Command(retired, reason))
    termination = transmit_control(acl)
    assert termination.payload == bytes(
        (ControlOpcode.LL_CIS_TERMINATE_IND, 1, 1, reason)
    )
    host.in_loop(acl.llcp.acknowledged, termination.payload, termination.procedure)
    if report_disconnect:
        host.ut_rx(
            hci.HCI_Disconnection_Complete_Event, connection_handle=retired, status=0
        )
    host.ut_rx_q_is_empty()
    for handle, count in ((retired, 3), (live, 4)):
        for sequence in range(count):
            host.send(
                hci.HCI_IsoDataPacket(
                    handle,
                    5,
                    b'x',
                    2,
                    packet_sequence_number=sequence,
                    iso_sdu_length=1,
                    packet_status_flag=0,
                )
            )
    assert not manager.iso.get_stream(retired, True).queue
    assert f'No active ISO data handle 0x{retired:04X}' not in caplog.text
    assert [
        sdu.sequence_number for sdu in manager.iso.get_stream(live, True).queue
    ] == list(range(4))
    if not report_disconnect:
        for _ in range(3):
            host.ut_rx(
                hci.HCI_Number_Of_Completed_Packets_Event,
                connection_handles=[retired],
                num_completed_packets=[1],
            )
    host.ut_rx_q_is_empty()
    host.cmd(hci.HCI_LE_Remove_ISO_Data_Path_Command(retired, 1))


@pytest.mark.parametrize('directions', [(0,), (1,), (0, 1)])
def test_cis_removes_only_configured_iso_data_paths(host, directions):
    """Every requested direction needs a data path (Core Vol 4, E, 7.8.110)."""
    sizes = tuple(32 if direction in directions else 0 for direction in (0, 1))
    (handle,) = configure_cig(host, sizes)
    configured = directions[0]
    setup_path(host, handle, configured)
    for mask in (1 << (1 - configured), 3):
        host.cmd(
            hci.HCI_LE_Remove_ISO_Data_Path_Command(handle, mask),
            ErrorCode.COMMAND_DISALLOWED_ERROR,
        )
    if len(directions) == 2:
        setup_path(host, handle, 1)
        mask = 3
    else:
        mask = 1 << configured
    remove_path = hci.HCI_LE_Remove_ISO_Data_Path_Command(handle, mask)
    host.cmd(remove_path)
    host.cmd(remove_path, ErrorCode.COMMAND_DISALLOWED_ERROR)


def test_bis_removes_configured_iso_data_path(host):
    """Removing an input BIS path permits setting it up again (7.8.110)."""
    handle = establish(host)
    setup_path(host, handle)
    for mask in (2, 3):
        host.cmd(
            hci.HCI_LE_Remove_ISO_Data_Path_Command(handle, mask),
            ErrorCode.COMMAND_DISALLOWED_ERROR,
        )
    host.cmd(hci.HCI_LE_Remove_ISO_Data_Path_Command(handle, 1))
    setup_path(host, handle)


def test_cis_request_handle_known_before_any_iso_path_exists(host):
    """Before Accept, an incoming CIS Request has a handle and no data path."""
    host.cmd(
        hci.HCI_LE_Set_Host_Feature_Command(
            hci.LeFeature.CONNECTED_ISOCHRONOUS_STREAM, 1
        )
    )
    connection = host.connection(hci.Role.PERIPHERAL)
    direction = CisDirection(Phy.LE_1M, 32, 1, 1, 20_000, 32)
    params = CisEventParameters(direction, direction, 20_000, 0, 1, False, 0, 0)
    request = CisRequest(1, 1, params, CisWindow(2000, 2000, 6))
    host.in_loop(host.link.roles.cig.control, connection, request.encode())
    event = host.ut_rx(hci.HCI_LE_CIS_Request_Event)
    host.cmd(
        hci.HCI_LE_Remove_ISO_Data_Path_Command(event.cis_connection_handle, 1),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    host.cmd(
        hci.HCI_LE_Remove_ISO_Data_Path_Command(0x0EFF, 1),
        ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR,
    )


def test_framed_sdu_with_unrepresentable_offset_releases_credit(host):
    """A late framed SDU releases its credit without interrupting the next SDU."""
    handle = establish(host, framing=1, max_pdu=40)
    setup_path(host, handle)
    now = host.link.now_us
    for sequence, timestamp in enumerate((now - 17000000, now)):
        host.send(
            hci.HCI_IsoDataPacket(
                handle,
                9,
                bytes([sequence]),
                2,
                time_stamp=timestamp & 0xFFFFFFFF,
                packet_sequence_number=sequence,
                iso_sdu_length=1,
                packet_status_flag=0,
            )
        )
    advance(host, now + 10000)
    host.ut_rx(hci.HCI_Number_Of_Completed_Packets_Event, num_completed_packets=[2])
    result = host.cmd(hci.HCI_LE_Read_ISO_TX_Sync_Command(handle))
    assert result.packet_sequence_number == 1
    assert host.radio.sent[-1].pdu[2:4] == b'\x02\x04'
    assert host.radio.sent[-1].pdu[7:] == b'\x01'


@pytest.mark.parametrize(
    'framed,mode,reported', [(False, 0, 0), (True, 0, 1), (True, 1, 2)]
)
def test_big_info_report_framing_mode(host, framed, mode, reported):
    """BIGInfo reports the advertised SDU framing and segmentation mode."""
    host.notify('on_big_info', 3, bis_info(framed=framed, framing_mode=mode))
    host.ut_rx(hci.HCI_LE_BIGInfo_Advertising_Report_Event, framing=reported)


def test_big_termination_uses_control_instant_and_releases_paths(host):
    """Host termination repeats a BIG Control PDU until its six-event instant."""
    handle = establish(host)
    host.cmd_status(hci.HCI_LE_Terminate_BIG_Command(0, 0x13))
    advance(host, 85000)
    host.ut_rx(hci.HCI_LE_Terminate_BIG_Complete_Event, big_handle=0, reason=0x16)
    controls = [p.pdu for p in host.radio.sent if p.pdu[0] & 3 == 3]
    assert len(controls) == 6
    assert len(set(controls)) == 1
    assert controls[0] == bytes.fromhex('070401130700')
    assert all(p.pdu[0] & 0x20 for p in host.radio.sent[2:20] if p.pdu[0] & 3 != 3)
    assert (
        handle not in host.link.roles.iso.streams
        and not host.link.roles.broadcast.groups
    )


def receiver(host, info, code=bytes(16), *, timeout=10):
    sync = PeriodicSync(PEERS[0], 0, 1000000, 1000000, established=True, handle=3)
    host.link.syncs[3] = sync
    host.in_loop(
        host.link.roles.broadcast.observed_info,
        sync,
        bytes([len(info.encode()) + 1, 0x2C]) + info.encode(),
        10,
    )
    host.ut_rx(hci.HCI_LE_BIGInfo_Advertising_Report_Event, sync_handle=3)
    host.cmd_status(
        hci.HCI_LE_BIG_Create_Sync_Command(
            0, 3, int(info.encrypted), code, 0, timeout, [1]
        )
    )


def test_pending_big_sync_cancel_replies_before_notification(host):
    """A synchronous cancellation follows the same HCI response ordering as ACL."""
    receiver(host, bis_info(offset_us=9990))
    command = hci.HCI_LE_BIG_Terminate_Sync_Command(0)
    host.send(command)
    host.ut_rx(hci.HCI_Command_Complete_Event, command_opcode=command.op_code)
    host.ut_rx(
        hci.HCI_LE_BIG_Sync_Established_Event,
        status=ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR,
        big_handle=0,
    )
    host.ut_rx_q_is_empty()


def receive_packet(
    host,
    info,
    event,
    payload,
    *,
    subevent=0,
    valid_crc=True,
    code=bytes(16),
    llid=0,
    drift_us=0,
):
    channel = isochronous_channels(
        event, info.access_address(1), info.channel_map, info.nse
    )[subevent]
    if info.encrypted:
        payload = BisCipher(
            group_session_key(code, info.gskd), info.giv, info.access_address(1)
        ).encrypt(llid, payload, event * info.bn + subevent % info.bn)
    host.radio.script.append(
        Air(
            bytes([llid, len(payload)]) + payload,
            at=10000
            + event * info.interval_us
            + subevent * info.sub_interval_us
            + drift_us,
            channel=channel,
            phy=info.phy,
            access_address=info.access_address(1),
            valid_crc=valid_crc,
        )
    )


@pytest.mark.parametrize('phy', list(Phy))
@pytest.mark.parametrize('encrypted', [False, True])
def test_receiver_repeated_payload_crc_recovery_and_iso_delivery(host, phy, encrypted):
    """A receiver recovers from CRC loss and delivers each repeated SDU once."""
    info = bis_info(
        offset_us=9990,
        iso_interval=16,
        sub_interval_us=4000,
        bis_spacing_us=8000,
        sdu_interval_us=20000,
        phy=phy,
        giv=bytes(range(8)) if encrypted else b'',
        gskd=bytes(range(16)) if encrypted else b'',
    )
    receiver(host, info)
    receive_packet(host, info, 0, b'first')
    advance(host, 17000)
    event = host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0)
    handle = event.connection_handle[0]
    setup_path(host, handle, 1)
    receive_packet(host, info, 1, b'second', valid_crc=False)
    receive_packet(host, info, 1, b'second', subevent=1)
    advance(host, 30000 + info.sync_delay_us + 1)
    host.ut_rx(
        hci.HCI_IsoDataPacket,
        connection_handle=handle,
        iso_sdu_fragment=b'second',
        packet_status_flag=0,
        time_stamp=30000 + info.sync_delay_us,
    )
    host.ut_rx_q_is_empty()


@pytest.mark.parametrize('delay_us', [0, 100000])
def test_iso_output_delivery_uses_synchronization_time_and_controller_delay(
    host, delay_us
):
    """The output path starts transfer at the synchronization reference plus delay."""
    info = bis_info(
        offset_us=9990,
        iso_interval=16,
        sub_interval_us=4000,
        bis_spacing_us=8000,
        sdu_interval_us=20000,
    )
    receiver(host, info, timeout=100)
    receive_packet(host, info, 0, b'first')
    advance(host, 17000)
    handle = host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event).connection_handle[0]
    host.cmd(
        hci.HCI_LE_Setup_ISO_Data_Path_Command(
            handle, 1, 0, hci.CodingFormat(hci.CodecID.TRANSPARENT), delay_us, b''
        )
    )
    receive_packet(host, info, 1, b'data')
    reference = 30000 + info.sync_delay_us
    advance(host, reference + delay_us - 1)
    host.ut_rx_q_is_empty()
    advance(host, reference + delay_us)
    host.ut_rx(hci.HCI_IsoDataPacket, time_stamp=reference, iso_sdu_fragment=b'data')


def test_receiver_inherits_periodic_sca_and_tracks_clock_drift(host):
    """The BIS receive window uses SyncInfo's SCA across long event intervals."""
    info = bis_info(offset_us=9990, iso_interval=800, sdu_interval_us=1000000)
    receiver(host, info, timeout=200)
    host.link.syncs[3].info = SyncInfo(
        9990, 800, info.channel_map, 0x9A328370, 0x123456, 0, sca=0
    )
    receive_packet(host, info, 0, b'first')
    advance(host, 17000)
    event = host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0)
    setup_path(host, event.connection_handle[0], 1)
    receive_packet(host, info, 1, b'drift', drift_us=400)
    advance(host, 1017000)
    host.ut_rx(hci.HCI_LE_Periodic_Advertising_Sync_Lost_Event, sync_handle=3)
    host.ut_rx(hci.HCI_IsoDataPacket, iso_sdu_fragment=b'drift', packet_status_flag=0)
    group = host.link.roles.broadcast.groups[0]
    assert group.sca == 0 and group.last_rx_us == 1010400


@pytest.mark.parametrize('drift_us', [-60, 60], ids=['early', 'late'])
@pytest.mark.parametrize('change_sca', [False, True], ids=['50ppm', '500ppm'])
def test_bis_receive_window_follows_local_sleep_clock(host, drift_us, change_sca):
    """Use the current local SCA for the first BIS subevent (Core Vol 6, B, 4.2.4)."""
    info = bis_info(offset_us=9990, iso_interval=80, sdu_interval_us=100_000)
    receiver(host, info, timeout=100)
    host.link.syncs[3].info = SyncInfo(
        9990, 80, info.channel_map, 0x9A328370, 0x123456, 0, sca=LL_SCA_50_PPM
    )
    receive_packet(host, info, 0, b'first')
    advance(host, 17_000)
    handle = host.ut_rx(
        hci.HCI_LE_BIG_Sync_Established_Event, status=0
    ).connection_handle[0]
    setup_path(host, handle, 1)
    if change_sca:
        host.cmd(hci.HCI_LE_Modify_Sleep_Clock_Accuracy_Command(1))
    receive_packet(host, info, 1, b'edge', drift_us=drift_us)
    advance(host, 117_000)
    group = host.link.roles.broadcast.groups[0]
    if change_sca:
        host.ut_rx(
            hci.HCI_IsoDataPacket,
            connection_handle=handle,
            iso_sdu_fragment=b'edge',
            packet_status_flag=0,
        )
        assert group.last_rx_us == 110_000 + drift_us
    else:
        host.ut_rx(
            hci.HCI_IsoDataPacket, connection_handle=handle, packet_status_flag=2
        )
        assert group.last_rx_us == 10_000
    host.ut_rx_q_is_empty()


def test_receiver_wrong_broadcast_code_is_a_mic_failure(host):
    """A wrong Broadcast_Code cannot establish an authenticated BIS stream."""
    info = bis_info(offset_us=9990, giv=bytes(range(8)), gskd=bytes(range(16)))
    receiver(host, info, bytes([1]) * 16)
    receive_packet(host, info, 0, b'authenticated')
    advance(host, 15000)
    host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0x3D)
    assert not host.link.roles.iso.streams and not host.link.roles.broadcast.groups


def test_receiver_times_out_after_six_listened_big_events(host):
    """BIG establishment allows six events from the first listening opportunity."""
    receiver(host, bis_info(offset_us=9990), timeout=100)
    advance(host, 59000)
    host.ut_rx_q_is_empty()
    advance(host, 62000)
    host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0x3E, connection_handle=[])
    assert not host.link.roles.broadcast.groups


def test_big_supervision_timeout_is_at_least_six_iso_intervals(host):
    """An established BIG survives the interval to the next valid BIS packet."""
    info = bis_info(offset_us=9990, iso_interval=320, sdu_interval_us=400000)
    receiver(host, info)
    for event in (0, 1):
        receive_packet(host, info, event, b'data')
    advance(host, 420000)
    host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0)
    assert host.link.roles.broadcast.groups[0].last_rx_us == 410000
    advance(host, 2700000)
    host.ut_rx(hci.HCI_LE_Periodic_Advertising_Sync_Lost_Event, sync_handle=3)
    assert 0 in host.link.roles.broadcast.groups
    advance(host, 2811000)
    host.ut_rx(hci.HCI_LE_BIG_Sync_Lost_Event, reason=0x08)


def test_new_periodic_sync_does_not_inherit_another_peers_big_info(host):
    """Reuse of a PA sync handle cannot select the previous peer's BIGInfo."""
    first = PeriodicSync(PEERS[0], 0, 1000000, 1000000, established=True, handle=1)
    host.link.syncs[1] = first
    encrypted = bis_info(giv=bytes(8), gskd=bytes(16)).encode()
    host.in_loop(
        host.link.roles.broadcast.observed_info,
        first,
        bytes([len(encrypted) + 1, 0x2C]) + encrypted,
        0,
    )
    host.ut_rx(hci.HCI_LE_BIGInfo_Advertising_Report_Event, sync_handle=1)
    host.cmd(hci.HCI_LE_Periodic_Advertising_Terminate_Sync_Command(1))
    second = PeriodicSync(PEERS[1], 0, 1000000, 1000000, established=True, handle=1)
    host.link.syncs[1] = second
    host.cmd_status(hci.HCI_LE_BIG_Create_Sync_Command(0, 1, 0, bytes(16), 0, 10, [1]))
    advance(host, 5)
    host.ut_rx_q_is_empty()
    info = bis_info(offset_us=9990)
    clear = info.encode()
    host.in_loop(
        host.link.roles.broadcast.observed_info,
        second,
        bytes([len(clear) + 1, 0x2C]) + clear,
        10,
    )
    host.ut_rx(hci.HCI_LE_BIGInfo_Advertising_Report_Event, sync_handle=1)
    receive_packet(host, info, 0, b'new')
    advance(host, 17000)
    host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0)


def test_host_termination_during_a_big_event_starts_on_the_next_event(host):
    """A Host command arriving between subevents cannot change that event's CSSN."""
    establish(host)
    original = host.radio.transmit
    injected = False

    async def transmit(*args, **kwargs):
        nonlocal injected
        end = await original(*args, **kwargs)
        if not injected:
            injected = True
            host.controller.on_packet(bytes(hci.HCI_LE_Terminate_BIG_Command(0, 0x13)))
        return end

    host.radio.transmit = transmit
    advance(host, 20000)
    host.ut_rx(
        hci.HCI_Command_Status_Event,
        status=0,
        command_opcode=hci.HCI_LE_TERMINATE_BIG_COMMAND,
    )
    assert [packet.pdu[0] & 0x3C for packet in host.radio.sent[2:4]] == [0, 0]
    advance(host, 90000)
    host.ut_rx(hci.HCI_LE_Terminate_BIG_Complete_Event, reason=0x16)
    controls = [packet for packet in host.radio.sent if packet.pdu[0] & 3 == 3]
    assert len(controls) == 6
    assert len({packet.pdu for packet in controls}) == 1
    assert int.from_bytes(controls[0].pdu[-2:], 'little') == 8


def test_big_termination_accepts_controller_error_codes_and_validates_before_cancel(
    host,
):
    """BIG termination reasons follow Vol 4, Part E, 7.8.105's error-code list."""
    advertising(host)
    host.cmd_status(create_big())
    host.cmd_status(hci.HCI_LE_Terminate_BIG_Command(0, 0xFF), 0x12)
    assert not host.link.roles.broadcast.groups[0].cancelled
    advance(host, 10000)
    host.ut_rx(hci.HCI_LE_Create_BIG_Complete_Event, status=0)
    host.cmd_status(hci.HCI_LE_Terminate_BIG_Command(0, 0x3D))
    advance(host, 90000)
    host.ut_rx(hci.HCI_LE_Terminate_BIG_Complete_Event, reason=0x16)
    controls = [p.pdu[2:] for p in host.radio.sent if p.pdu[0] & 3 == 3]
    assert controls and all(p[:2] == b'\x01\x3d' for p in controls)


def test_channel_map_state_waits_for_its_instant(host):
    """Preparing the next event must not publish its new channel map early."""
    establish(host)
    group = host.link.roles.broadcast.groups[0]
    old = group.info.channel_map
    new = 0x0AAAAAAAAA
    host.cmd(
        hci.HCI_LE_Set_Host_Channel_Classification_Command(new.to_bytes(5, 'little'))
    )
    instant = group.pending_control.instant
    anchor = group.next_us + (instant - group.counter) * group.info.interval_us
    advance(host, anchor - 61)
    assert group.info.channel_map == old
    advance(host, anchor + 1000)
    assert group.info.channel_map == new


def test_channel_classification_during_a_pending_update_is_not_lost(host):
    """A new Host classification is retained while a BIG map update is pending."""
    establish(host)
    maps = (0x0AAAAAAAAA, 0x1555555555)
    for channel_map in maps:
        host.cmd(
            hci.HCI_LE_Set_Host_Channel_Classification_Command(
                channel_map.to_bytes(5, 'little')
            )
        )
    advance(host, 200000)
    assert host.link.roles.broadcast.groups[0].info.channel_map == maps[-1]
    controls = [p.pdu for p in host.radio.sent if p.pdu[0] & 3 == 3]
    assert {int.from_bytes(p[3:8], 'little') for p in controls} == set(maps)


@pytest.mark.parametrize('encrypted', [False, True])
@pytest.mark.parametrize('adi', [False, True])
@pytest.mark.parametrize('length', [0, 400])
def test_biginfo_coexists_with_periodic_channel_map_adi_and_chained_data(
    host, encrypted, adi, length
):
    """ACAD scheduling respects ExtHdrLen while PA and BIG update their maps."""
    advertising(host)
    if length:
        operation = hci.HCI_LE_Set_Extended_Advertising_Data_Command.Operation
        for mode in (operation.FIRST_FRAGMENT, operation.LAST_FRAGMENT):
            host.cmd(
                hci.HCI_LE_Set_Periodic_Advertising_Data_Command(
                    0, mode, bytes(length // 2)
                )
            )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1 | int(adi) << 1, 0))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))
    host.cmd_status(create_big(encryption=int(encrypted)))
    advance(host, 50000)
    host.ut_rx(hci.HCI_LE_Create_BIG_Complete_Event, status=0)
    channel_map = 0x0AAAAAAAAA
    host.cmd(
        hci.HCI_LE_Set_Host_Channel_Classification_Command(
            channel_map.to_bytes(5, 'little')
        )
    )
    advance(host, 250000)
    item = host.link.advertisers[0]
    periodic = [p for p in host.radio.sent if p.access_address == item.periodic_aa]
    assert periodic
    structures = [
        dict(acad_structures(ExtendedPdu.decode(p.pdu).acad)) for p in periodic
    ]
    assert any(0x28 in fields for fields in structures)
    if encrypted:
        assert all(0x2C not in fields for fields in structures if 0x28 in fields)
    assert item.periodic_channel_map == channel_map
    assert host.link.roles.broadcast.groups[0].info.channel_map == channel_map
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Data_Command(0, 3, b''))
    host.radio.sent.clear()
    advance(host, 300000)
    assert any(
        0x2C in dict(acad_structures(ExtendedPdu.decode(p.pdu).acad))
        for p in host.radio.sent
        if p.access_address == item.periodic_aa
    )


def test_receiver_limits_pending_and_duplicate_big_synchronizations(host):
    """The controller may establish only one BIG sync at a time."""
    info = bis_info(offset_us=9990)
    receiver(host, info)
    host.link.syncs[4] = PeriodicSync(
        PEERS[1], 0, 1000000, 1000000, established=True, handle=4
    )
    other = hci.HCI_LE_BIG_Create_Sync_Command(1, 4, 0, bytes(16), 0, 10, [1])
    host.cmd_status(other, 0x0C)
    assert (
        host.connection().handle not in host.link.roles.broadcast.connection_handles()
    )
    receive_packet(host, info, 0, b'first')
    advance(host, 17000)
    host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0)
    host.cmd_status(
        hci.HCI_LE_BIG_Create_Sync_Command(1, 3, 0, bytes(16), 0, 10, [1]), 0x0C
    )
    host.cmd_status(other)


def test_receiver_rejects_more_bises_than_advertised(host):
    """Requesting two BISes from a one-BIS BIG reports Unsupported Parameter."""
    sync = PeriodicSync(PEERS[0], 0, 1000000, 1000000, established=True, handle=3)
    host.link.syncs[3] = sync
    data = bis_info().encode()
    host.in_loop(
        host.link.roles.broadcast.observed_info,
        sync,
        bytes([len(data) + 1, 0x2C]) + data,
        0,
    )
    host.ut_rx(hci.HCI_LE_BIGInfo_Advertising_Report_Event)
    host.cmd_status(
        hci.HCI_LE_BIG_Create_Sync_Command(0, 3, 0, bytes(16), 0, 10, [1, 2])
    )
    advance(host, 1)
    host.ut_rx(hci.HCI_LE_BIG_Sync_Established_Event, status=0x11, connection_handle=[])


@pytest.mark.parametrize('length,without_adi,with_adi', [(93, 8, 8), (63, 6, 7)])
def test_disabled_periodic_train_can_grow_within_host_interval_range(
    host, length, without_adi, with_adi
):
    """Create BIG checks the maximum interval of a disabled PA train."""
    host.cmd(extended_parameters(secondary_advertising_phy=Phy.LE_CODED))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 6, 16, 0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Data_Command(0, 3, bytes(length)))
    host.cmd_status(create_big())
    assert host.link.advertisers[0].periodic_interval == without_adi
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(3, 0))
    assert host.link.advertisers[0].periodic_interval == with_adi


@pytest.mark.parametrize('wait', ['tx', 'rx'])
def test_reset_and_handle_reuse_during_cis_subevent(host, wait):
    """An in-flight PHY operation belongs to its CIS, even after handle reuse."""
    feature = hci.HCI_LE_Set_Host_Feature_Command(
        hci.LeFeature.CONNECTED_ISOCHRONOUS_STREAM, 1
    )
    host.cmd(feature)
    (handle,) = configure_cig(host, (32, 32))
    acl = host.connection()
    acl.peer_features = LeFeatureMask.CONNECTED_ISOCHRONOUS_STREAM_PERIPHERAL
    host.cmd_status(hci.HCI_LE_Create_CIS_Command([handle], [acl.handle]))
    manager = host.link.roles.cig
    acl.llcp.start_deferred()
    request = transmit_control(acl).payload
    acl.control(
        bytes([ControlOpcode.LL_CIS_RSP]) + CisRequest.decode(request).window.encode()
    )
    indication = transmit_control(acl)
    acl.llcp.acknowledged(indication.payload, indication.procedure)
    old_stream = manager.streams[handle]
    event = old_stream.event
    receive_calls = []

    def reset_and_configure():
        for command in (
            hci.HCI_Reset_Command(),
            hci.HCI_Set_Event_Mask_Command(bytes([0xFF]) * 8),
            hci.HCI_LE_Set_Event_Mask_Command(LE_EVENT_MASK_V1.to_bytes(8, 'little')),
            feature,
            hci.HCI_LE_Set_CIG_Parameters_Command(
                1, 10000, 10000, 0, 0, 0, 40, 40, [1], [32], [32], [1], [1], [0], [0]
            ),
        ):
            host.controller.on_packet(bytes(command))

    transmit = host.radio.transmit

    async def return_tx(*args, **kwargs):
        end = await transmit(*args, **kwargs)
        if wait == 'tx':
            reset_and_configure()
        return end

    async def return_rx(channel, until_us, *, start_us, **kwargs):
        receive_calls.append(channel)
        reset_and_configure()
        end_us = start_us + Phy.LE_1M.airtime_us(2)
        host.radio.now_us = end_us - 1
        return Received(bytes([CIS_NPI, 0]), -40, start_us, end_us, True)

    host.radio.transmit = return_tx
    host.radio.receive = return_rx
    host.loop.run_until_complete(manager.run(event))
    host._drain()

    assert len(receive_calls) == int(wait == 'rx')
    assert manager.streams[handle] is not old_stream
    assert manager.streams[handle].stage == Setup.CONFIGURED
    assert host.controller.le_procedures.iso_events.cis_established[handle] is False
    assert not any(
        isinstance(packet, hci.HCI_LE_CIS_Established_Event) for packet in host.events
    )
    assert event.counter == 0


def test_reset_and_handle_reuse_during_control_subevent(host):
    """A completed control TX cannot commit state to a replacement BIG."""
    establish(host, num_bis=2)
    host.cmd_status(hci.HCI_LE_Terminate_BIG_Command(0, 0x13))
    transmit = host.radio.transmit

    async def reset_during_control(channel, pdu, **parameters):
        end = await transmit(channel, pdu, **parameters)
        if pdu[0] & 3 == 3:
            host.radio.transmit = transmit
            for command in (
                hci.HCI_Reset_Command(),
                extended_parameters(),
                hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 16, 16, 0),
                create_big(),
            ):
                host.controller.on_packet(bytes(command))
        return end

    host.radio.transmit = reset_during_control
    advance(host, 40000)
    assert len(host.link.roles.broadcast.groups[0].stream_handles) == 1
    assert host.link.roles.broadcast.groups[0].counter > 0


def test_framed_hci_timestamp_unwraps_at_the_controller_clock_boundary(host):
    """A 32-bit Host timestamp is resolved around the full Controller clock."""
    host.radio.now_us = (1 << 32) + 100
    advertising(host)
    host.cmd_status(create_big(framing=1, max_sdu=19, max_pdu=37))
    advance(host, host.radio.now_us + 1000)
    event = host.ut_rx(hci.HCI_LE_Create_BIG_Complete_Event, status=0)
    handle = event.connection_handle[0]
    setup_path(host, handle)
    host.send(
        hci.HCI_IsoDataPacket(
            handle,
            9,
            b'a',
            2,
            time_stamp=0xFFFFFFF0,
            packet_sequence_number=7,
            iso_sdu_length=1,
            packet_status_flag=0,
        )
    )
    advance(host, host.radio.now_us + 10000)
    host.ut_rx(hci.HCI_Number_Of_Completed_Packets_Event)
    packet = host.radio.sent[0]
    offset = int.from_bytes(packet.pdu[4:7], 'little')
    assert 0 < offset < 20000 and packet.pdu[7:] == b'a'
    result = host.cmd(hci.HCI_LE_Read_ISO_TX_Sync_Command(handle))
    assert result.packet_sequence_number == 7 and result.time_offset == offset


def test_reset_during_bis_transmission_cannot_publish_old_state(host):
    """Reset while an RF await is active releases the entire ISO lifetime."""
    establish(host)
    original = host.radio.transmit
    injected = False

    async def transmit(*args, **kwargs):
        nonlocal injected
        end = await original(*args, **kwargs)
        if not injected:
            injected = True
            host.controller.on_packet(bytes(hci.HCI_Reset_Command()))
        return end

    host.radio.transmit = transmit
    before = len(host.radio.sent)
    advance(host, 40000)
    host.ut_rx(hci.HCI_Command_Complete_Event, command_opcode=hci.HCI_RESET_COMMAND)
    assert len(host.radio.sent) == before + 1
    assert not host.link.roles.broadcast.groups and not host.link.roles.iso.streams
