# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Link Layer receive buffers and flow control (Core Vol 6, Part B, 4.5.9.1).

A received data PDU holds one of its connection's receive buffers until it has
gone to the Host. With Controller to Host flow control on and the Host's
buffers in use (Vol 4, Part E, 4.2), they fill up. A new data PDU then leaves
nextExpectedSeqNum unchanged, so the peer resends it.

Axes: {data, control, Empty PDU} x {buffer free, buffers full} x {plain,
encrypted} x role.
"""

import pytest

from bscontroller import hci
from bscontroller.linklayer import LlId
from tests.unit.linklayer.llcp.harness import ROLES, PacketCipher, version_ind

COMPLETED = hci.HCI_Host_Number_Of_Completed_Packets_Command


@pytest.fixture(params=ROLES, ids=['central', 'peripheral'])
def dut(iut, request):
    """A connection whose Host has one buffer and turned flow control on."""
    harness = iut(request.param)
    harness.hci(hci.HCI_Host_Buffer_Size_Command(251, 0, 1, 0))
    harness.hci(hci.HCI_Set_Controller_To_Host_Flow_Control_Command(1))
    harness.controller.events.clear()
    return harness


def fill(dut):
    """One PDU reaches the Host and two more fill both receive buffers."""
    for data in (b'one', b'two', b'three'):
        dut.lt_tx_data(data)
    assert dut.acl_received() == [b'one']


def test_full_receive_buffers_refuse_new_data(dut):
    """A data PDU that finds no free receive buffer is not acknowledged.

    Purpose: Verify that once the Host's buffers and both receive buffers are in
    use, a new data PDU leaves nextExpectedSeqNum unchanged and is not
    delivered, and that the peer's retransmission is taken once the Host frees
    a buffer (Vol 6, Part B, 4.5.9.1).

    Steps:
        1. The peer sends three PDUs: one reaches the Host, two fill the
           receive buffers.
        2. The peer sends a fourth PDU.
        3. The Host completes one packet; the peer resends the fourth PDU.

    Expected:
        - The fourth PDU leaves nextExpectedSeqNum unchanged and reaches nobody.
        - After the completion the Host gets the second PDU, and the resent
          fourth PDU advances nextExpectedSeqNum.
        - Later completions deliver the third and fourth PDUs in order.
    """
    fill(dut)
    nesn = dut.connection.event.rx_nesn
    dut.lt_tx_data(b'four')
    assert dut.connection.event.rx_nesn == nesn
    assert dut.acl_received() == []
    dut.hci(COMPLETED([dut.handle], [1]))
    assert dut.acl_received() == [b'two']
    dut.lt_tx_data(b'four')
    assert dut.connection.event.rx_nesn != nesn
    dut.hci(COMPLETED([dut.handle], [1]))
    dut.hci(COMPLETED([dut.handle], [1]))
    assert dut.acl_received() == [b'three', b'four']


def test_refused_data_still_acknowledges_our_packet(dut):
    """A refused data PDU still acknowledges the IUT's last packet.

    Purpose: Verify the NESN of a refused data PDU acknowledges the IUT's
    outstanding packet, which returns its Host credit (Vol 6, Part B, 4.5.9).

    Steps:
        1. Fill the receive buffers, then let the IUT send Host data.
        2. The peer sends a new data PDU that acknowledges it.

    Expected:
        - The PDU is refused, and the Host gets one completed packet for its
          data.
    """
    fill(dut)
    dut.connection.enqueue_acl(False, b'out')
    assert dut.lt_rx_data().payload == b'out'
    nesn = dut.connection.event.rx_nesn
    dut.lt_tx_data(b'four', ack=True)
    assert dut.connection.event.rx_nesn == nesn
    assert dut.completed_packets() == 1
    assert dut.connection.event.pending is None


@pytest.mark.parametrize(
    'llid,payload',
    [(LlId.CONTROL, version_ind()), (LlId.CONTINUATION, b'')],
    ids=['control', 'empty'],
)
def test_full_receive_buffers_take_control_and_empty_pdus(dut, llid, payload):
    """Control PDUs and Empty PDUs need no receive buffer.

    Purpose: Verify full receive buffers refuse only data with a payload: an LL
    Control PDU and an Empty PDU still advance nextExpectedSeqNum (Vol 6,
    Part B, 4.5.9.1).

    Steps:
        1. Fill the receive buffers.
        2. The peer sends the parametrized PDU.

    Expected:
        - nextExpectedSeqNum advances.
    """
    fill(dut)
    nesn = dut.connection.event.rx_nesn
    dut.lt_tx_raw(llid, payload)
    assert dut.connection.event.rx_nesn != nesn


def test_refused_encrypted_data_decrypts_when_resent(dut):
    """A refused encrypted PDU does not use up its packet counter.

    Purpose: Verify an encrypted data PDU refused for lack of a receive buffer
    is not decrypted, so the peer's identical retransmission authenticates with
    the same packet counter (Vol 6, Part B, 4.5.9.1; Vol 6, Part E, 2).

    Steps:
        1. Start on an encrypted link and fill the receive buffers.
        2. The peer encrypts one data PDU and sends it.
        3. The Host frees a buffer; the peer sends the same PDU again.

    Expected:
        - The first copy is refused; the second is accepted, the connection
          stays up and the Host finally gets its payload.
    """
    dut.enable_encryption()
    fill(dut)
    header = dut._header(LlId.START, ack=False)
    assert isinstance(dut.peer_cipher, PacketCipher)
    payload = dut.peer_cipher.encrypt(header, b'four')
    wire = bytes([header, len(payload)]) + payload
    nesn = dut.connection.event.rx_nesn
    assert dut.connection.accept(wire, True)
    assert dut.connection.event.rx_nesn == nesn
    dut.hci(COMPLETED([dut.handle], [1]))
    assert dut.connection.accept(wire, True)
    assert dut.connection.event.rx_nesn != nesn
    assert not dut.connection.closed
    dut.hci(COMPLETED([dut.handle], [1]))
    dut.hci(COMPLETED([dut.handle], [1]))
    assert dut.acl_received() == [b'two', b'three', b'four']
