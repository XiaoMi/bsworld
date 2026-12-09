# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller to Host data flow control (Core Vol 4, Part E, 4.2, 4.3,
7.3.38-7.3.40).

Matrix: received LL data x {flow control off, on} x {Host Buffer Size given or
not}; Host Number Of Completed Packets x {valid, beyond the sent packets,
malformed, flow control off, no connection}; Disconnection Complete and Reset;
Link Layer receive buffers per connection (Vol 6, Part B, 4.5.9.1).
"""

import pytest

from bscontroller import hci
from bscontroller.config import ControllerConfig
from bscontroller.linklayer import LlId
from bscontroller.linklayer.pdu import PDU_DATA_SN_MASK
from tests.unit.hci.harness import ErrorCode

FIRST = hci.HCI_ACL_PB_FIRST_FLUSHABLE
CONTINUATION = hci.HCI_ACL_PB_CONTINUATION
ACL = hci.HCI_AclDataPacket
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR


def receive(host, connection, payload, llid=LlId.START):
    """Accept one new LL data PDU from the peer."""
    sequence = PDU_DATA_SN_MASK if connection.event.rx_nesn else 0
    host.in_loop(
        connection.accept, bytes([llid | sequence, len(payload)]) + payload, True
    )


def host_buffers(host, length=27, count=2):
    host.cmd(hci.HCI_Host_Buffer_Size_Command(length, 0, count, 0))


def flow_control(host, enable=0x01):
    host.cmd(hci.HCI_Set_Controller_To_Host_Flow_Control_Command(enable))


def completed(host, handles, counts):
    """Send Host Number Of Completed Packets, which has no normal reply."""
    host.send(hci.HCI_Host_Number_Of_Completed_Packets_Command(handles, counts))


def payloads(host, count):
    return [host.ut_rx(ACL).data for _ in range(count)]


def test_flow_control_commands_are_supported(host):
    """The three Controller to Host flow control commands are supported.

    Purpose: Verify Read Local Supported Commands reports Set Controller To
    Host Flow Control, Host Buffer Size and Host Number Of Completed Packets
    (Vol 4, Part E, 6.27).

    Steps:
        1. Send Read Local Supported Commands.

    Expected:
        - Octet 10 has bits 5, 6 and 7 set.
    """
    result = host.cmd(hci.HCI_Read_Local_Supported_Commands_Command())
    assert result.supported_commands[10] & 0xE0 == 0xE0


def test_received_data_passes_at_once_by_default(host):
    """Without flow control, received data reaches the Host at once.

    Purpose: Verify that after power-on the Controller sends every received
    packet to the Host without waiting for completed packets, and unfragmented
    (Vol 4, Part E, 7.3.38, 7.3.39).

    Steps:
        1. Establish a connection and receive three LL data PDUs.

    Expected:
        - The Host receives three ACL packets with the PDU payloads.
    """
    connection = host.connection()
    for payload in (b'one', b'two', b'three'):
        receive(host, connection, payload)
    assert payloads(host, 3) == [b'one', b'two', b'three']
    host.ut_rx_q_is_empty()


@pytest.mark.parametrize(
    'llid,first', [(LlId.START, FIRST), (LlId.CONTINUATION, CONTINUATION)]
)
def test_received_data_is_fragmented_to_the_host_packet_length(host, llid, first):
    """Received data is fragmented to the Host's ACL packet length.

    Purpose: Verify the Controller fragments received data to
    Host_ACL_Data_Packet_Length, also with flow control off, and that only the
    first fragment of an L2CAP start keeps the start boundary flag (Vol 4,
    Part E, 5.4.2, 7.3.39).

    Steps:
        1. Send Host Buffer Size with a 4-octet ACL packet length.
        2. Receive a 10-octet LL data PDU with the parametrized LLID.

    Expected:
        - The Host receives 'abcd', 'efgh' and 'ij'. The first carries the PB
          flag of the LLID; the others are continuations.
    """
    connection = host.connection()
    host_buffers(host, length=4, count=10)
    receive(host, connection, b'abcdefghij', llid)
    packets = [host.ut_rx(ACL) for _ in range(3)]
    assert [packet.data for packet in packets] == [b'abcd', b'efgh', b'ij']
    assert [packet.pb_flag for packet in packets] == [first, CONTINUATION, CONTINUATION]
    host.ut_rx_q_is_empty()


def test_controller_holds_data_beyond_the_host_buffers(host):
    """The Controller sends no more packets than the Host has buffers.

    Purpose: Verify that with flow control on, the Controller holds received
    data while all Host buffers are in use, and sends it once the Host
    completes a packet, without answering Host Number Of Completed Packets
    (Vol 4, Part E, 4.2, 7.3.40).

    Steps:
        1. Send Host Buffer Size with two buffers and turn flow control on.
        2. Receive three LL data PDUs.
        3. Complete one packet.

    Expected:
        - The Host receives two packets, then nothing.
        - After the completion it receives the third packet and no Command
          Complete.
    """
    connection = host.connection()
    host_buffers(host, count=2)
    flow_control(host)
    for payload in (b'one', b'two', b'three'):
        receive(host, connection, payload)
    assert payloads(host, 2) == [b'one', b'two']
    host.ut_rx_q_is_empty()
    completed(host, [connection.handle], [1])
    assert payloads(host, 1) == [b'three']
    host.ut_rx_q_is_empty()


def test_host_buffers_are_shared_by_all_handles(host):
    """All handles share the Host buffers, in the order data arrives.

    Purpose: Verify the Host_Total_Num_ACL_Data_Packets buffers are one pool:
    data on another handle waits while one handle uses them all, and leaves in
    arrival order once a buffer is free (Vol 4, Part E, 7.3.39).

    Steps:
        1. Establish two connections; give the Host two buffers and turn flow
           control on.
        2. Receive two PDUs on the first connection, then one on each.
        3. Complete one packet of the first connection, then another.

    Expected:
        - The first two packets reach the Host; the second connection's packet
          follows the first completion and the first connection's last packet
          the second completion.
    """
    first, second = host.connection(), host.connection()
    host_buffers(host, count=2)
    flow_control(host)
    receive(host, first, b'1a')
    receive(host, first, b'1b')
    receive(host, second, b'2a')
    receive(host, first, b'1c')
    assert payloads(host, 2) == [b'1a', b'1b']
    host.ut_rx_q_is_empty()
    completed(host, [first.handle], [1])
    assert host.ut_rx(ACL, connection_handle=second.handle).data == b'2a'
    host.ut_rx_q_is_empty()
    completed(host, [first.handle], [1])
    assert host.ut_rx(ACL, connection_handle=first.handle).data == b'1c'


def test_disconnection_frees_the_host_buffers(host):
    """Disconnection Complete frees the handle's Host buffers.

    Purpose: Verify that after sending Disconnection Complete the Controller
    counts the handle's Host buffers as free and drops the data it still held
    for the handle (Vol 4, Part E, 4.3).

    Steps:
        1. Establish two connections; give the Host one buffer and turn flow
           control on.
        2. Receive two PDUs on the first connection and one on the second.
        3. Terminate the first connection.

    Expected:
        - Only the first PDU reaches the Host before the disconnection.
        - After Disconnection Complete the Host receives the second
          connection's packet, and nothing of the first connection's held data.
    """
    first, second = host.connection(), host.connection()
    host_buffers(host, count=1)
    flow_control(host)
    receive(host, first, b'sent')
    receive(host, first, b'held')
    receive(host, second, b'other')
    assert payloads(host, 1) == [b'sent']
    host.ut_rx_q_is_empty()
    host.in_loop(first.complete, ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR)
    host.ut_rx(hci.HCI_Disconnection_Complete_Event, connection_handle=first.handle)
    assert host.ut_rx(ACL, connection_handle=second.handle).data == b'other'
    host.ut_rx_q_is_empty()


def test_turning_flow_control_off_sends_held_data(host):
    """Turning flow control off sends the held data.

    Purpose: Verify that once the Host turns flow control off, the Controller
    sends the data it held without waiting for completed packets (Vol 4,
    Part E, 7.3.38).

    Steps:
        1. Give the Host one buffer, turn flow control on and receive two PDUs.
        2. Turn flow control off.

    Expected:
        - The second packet reaches the Host after the Command Complete.
    """
    connection = host.connection()
    host_buffers(host, count=1)
    flow_control(host)
    receive(host, connection, b'one')
    receive(host, connection, b'two')
    assert payloads(host, 1) == [b'one']
    flow_control(host, 0x00)
    assert payloads(host, 1) == [b'two']


@pytest.mark.parametrize(
    'handles,counts',
    [([0], [2]), ([0, 0], [1, 1]), ([0x0EFF], [1])],
    ids=['more-than-sent', 'repeated-handle', 'other-handle'],
)
def test_completing_more_than_was_sent_is_invalid(host, handles, counts):
    """Completing packets that were not sent is an invalid parameter.

    Purpose: Verify Host Number Of Completed Packets that completes more
    packets on a handle than the Controller sent returns Command Complete with
    Invalid HCI Command Parameters and frees no buffer (Vol 4, Part E, 7.3.40).

    Steps:
        1. Give the Host two buffers, turn flow control on and receive one PDU.
        2. Complete the parametrized packets; handle 0 stands for the
           connection.
        3. Receive two more PDUs.

    Expected:
        - The command returns Invalid HCI Command Parameters.
        - Only one more packet reaches the Host: the first one still holds a
          buffer.
    """
    connection = host.connection()
    host_buffers(host, count=2)
    flow_control(host)
    receive(host, connection, b'one')
    assert payloads(host, 1) == [b'one']
    handles = [connection.handle if handle == 0 else handle for handle in handles]
    host.cmd(hci.HCI_Host_Number_Of_Completed_Packets_Command(handles, counts), INVALID)
    receive(host, connection, b'two')
    receive(host, connection, b'three')
    assert payloads(host, 1) == [b'two']
    host.ut_rx_q_is_empty()


def test_malformed_completed_packets_is_invalid(host):
    """A malformed Host Number Of Completed Packets is answered.

    Purpose: Verify a Host Number Of Completed Packets whose pairs do not match
    Num_Handles returns Command Complete with Invalid HCI Command Parameters
    (Vol 4, Part E, 7.3.40).

    Steps:
        1. Send the command with Num_Handles 1 and only a handle.

    Expected:
        - A Command Complete reports Invalid HCI Command Parameters.
    """
    host.connection()
    reply = host.reply(
        hci.HCI_Command(
            bytes([1, 0x01, 0x00]),
            op_code=hci.HCI_HOST_NUMBER_OF_COMPLETED_PACKETS_COMMAND,
        )
    )
    assert isinstance(reply, hci.HCI_Command_Complete_Event)
    assert reply.return_parameters.status == INVALID


@pytest.mark.parametrize('connected', [True, False], ids=['off', 'no-connection'])
def test_completed_packets_are_ignored(host, connected):
    """Host Number Of Completed Packets is ignored when it cannot apply.

    Purpose: Verify the Controller ignores Host Number Of Completed Packets,
    without any event, while flow control is off or no connection exists
    (Vol 4, Part E, 7.3.38, 7.3.40).

    Steps:
        1. Either establish a connection with flow control off, or turn flow
           control on without a connection.
        2. Complete more packets than were sent.

    Expected:
        - The Host receives no event.
    """
    if connected:
        handle = host.connection().handle
    else:
        handle = 0x0001
        host_buffers(host)
        flow_control(host)
    completed(host, [handle], [5])
    host.ut_rx_q_is_empty()


def test_reset_restores_unlimited_unfragmented_delivery(host):
    """Reset turns flow control off and forgets the Host buffer size.

    Purpose: Verify that after HCI_Reset received data reaches the Host
    unfragmented and without a buffer limit (Vol 4, Part E, 7.3.2, 7.3.38,
    7.3.39).

    Steps:
        1. Send Host Buffer Size with a 4-octet length and one buffer, and turn
           flow control on.
        2. Reset, then establish a connection and receive two 8-octet PDUs.

    Expected:
        - The Host receives both payloads whole.
    """
    host_buffers(host, length=4, count=1)
    flow_control(host)
    host.cmd(hci.HCI_Reset_Command())
    connection = host.connection()
    receive(host, connection, b'abcdefgh')
    receive(host, connection, b'ijklmnop')
    assert payloads(host, 2) == [b'abcdefgh', b'ijklmnop']
    host.ut_rx_q_is_empty()


@pytest.mark.parametrize(
    'command',
    [
        hci.HCI_Set_Controller_To_Host_Flow_Control_Command(0x04),
        hci.HCI_Host_Buffer_Size_Command(0, 0, 1, 0),
        hci.HCI_Host_Buffer_Size_Command(27, 0, 0, 0),
        hci.HCI_Host_Buffer_Size_Command(27, 0, 1, 1),
    ],
    ids=['reserved-enable', 'acl-length-0', 'acl-count-0', 'sync-length-0'],
)
def test_out_of_range_parameters_are_invalid(host, command):
    """Out-of-range flow control parameters are rejected.

    Purpose: Verify a reserved Flow_Control_Enable value, a zero ACL packet
    length or count, and a zero synchronous length for a nonzero synchronous
    count return Invalid HCI Command Parameters (Vol 4, Part E, 7.3.38,
    7.3.39).

    Steps:
        1. Send the parametrized command.

    Expected:
        - The command returns Invalid HCI Command Parameters.
    """
    host.cmd(command, INVALID)


def refused(host, connection, payload):
    """Whether the Link Layer leaves a new data PDU unacknowledged."""
    nesn = connection.event.rx_nesn
    receive(host, connection, payload)
    return connection.event.rx_nesn == nesn


def test_each_connection_has_its_own_receive_buffers(host):
    """Receive buffers are per connection; the Host buffers are shared.

    Purpose: Verify that held data fills only its own connection's two Link
    Layer receive buffers: once they are full that connection refuses new
    data, while another connection still takes two PDUs (Vol 6, Part B,
    4.5.9.1; Vol 4, Part E, 4.2).

    Steps:
        1. Give the Host one buffer and turn flow control on.
        2. Send four PDUs on the first connection, then three on the second.

    Expected:
        - The first PDU reaches the Host; on each connection the next two are
          held and the one after them is refused.
    """
    first, second = host.connection(), host.connection()
    host_buffers(host, count=1)
    flow_control(host)
    assert [refused(host, first, data) for data in (b'1a', b'1b', b'1c', b'1d')] == [
        False,
        False,
        False,
        True,
    ]
    assert [refused(host, second, data) for data in (b'2a', b'2b', b'2c')] == [
        False,
        False,
        True,
    ]
    assert payloads(host, 1) == [b'1a']
    host.ut_rx_q_is_empty()


def test_receive_buffer_count_is_configurable(configured):
    """``acl_rx_packet_count`` sets the receive buffers per connection.

    Purpose: Verify a Controller configured with one receive buffer per
    connection refuses the second held PDU (Vol 6, Part B, 4.5.9.1).

    Steps:
        1. Configure one receive buffer; give the Host one buffer and turn flow
           control on.
        2. Send three PDUs.

    Expected:
        - The first reaches the Host, the second is held and the third is
          refused.
    """
    host = configured(ControllerConfig(acl_rx_packet_count=1))
    connection = host.connection()
    host_buffers(host, count=1)
    flow_control(host)
    assert [refused(host, connection, data) for data in (b'a', b'b', b'c')] == [
        False,
        False,
        True,
    ]
