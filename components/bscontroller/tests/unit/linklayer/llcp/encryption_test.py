# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Encryption Start/Pause, LE Ping and Authenticated Payload Timeout (Core Vol 6,
Part B, 5.1.3, 5.1.8, 5.4).

Matrix: {Central local, Peripheral remote} x {start, refresh} x {success, key
missing, rejected, unsupported, timeout, MIC failure, unexpected PDU}, plus the
data-pause rules that surround every step. All encrypted PDUs are produced and
checked by an independent peer cipher derived from the on-air SKD/IV values.

Scenarios use the Lower Tester / Upper Tester harness (llcp/harness.py); the
peer-side session key is installed with install_peer_cipher / enable_encryption so
that AES-CCM, MIC failures and plaintext/encrypted RX transitions are exercised on
real traffic.
"""

from struct import pack

import pytest

from bscontroller.linklayer import LL_CONN_INTERVAL_UNIT_US, LL_RESPONSE_TIMEOUT_US
from bscontroller.linklayer.encryption import State
from bscontroller.linklayer.features import LeFeatureMask
from bscontroller.linklayer.packet_control import ReceiveContext
from tests.unit.linklayer.llcp.harness import (
    LTK,
    PHY_1M,
    PROCEDURE_COLLISION,
    ErrorCode,
    LlId,
    Opcode,
    enc_req,
    enc_rsp,
    hci,
    pdu,
    phy_rsp,
    phy_update_ind,
    reject_ext_ind,
    reject_ind,
    unknown_rsp,
    version_ind,
)

RAND = bytes(range(1, 9))
EDIV = 0x1234
CHANGED = hci.HCI_Encryption_Change_Event
REFRESHED = hci.HCI_Encryption_Key_Refresh_Complete_Event
LTK_REQUEST = hci.HCI_LE_Long_Term_Key_Request_Event
DISCONNECTED = hci.HCI_Disconnection_Complete_Event
MIC_FAILURE = ErrorCode.CONNECTION_TERMINATED_DUE_TO_MIC_FAILURE_ERROR
KEY_MISSING = ErrorCode.PIN_OR_KEY_MISSING_ERROR
ON = hci.HCI_Encryption_Change_Event.Enabled.E0_OR_AES_CCM
OFF = hci.HCI_Encryption_Change_Event.Enabled.OFF


def encrypted(dut):
    security = dut.connection.packet_security
    return security.tx_enabled, security.rx_enabled


def assert_data_paused(dut):
    """Queued Host data stays queued; only an Empty PDU goes out (5.1.3.1)."""
    dut.connection.enqueue_acl(False, b'paused')
    dut.event_prepare()
    dut.lt_rx_empty()
    dut.event_done()
    assert dut.connection.event.queue[-1].payload == b'paused'


# ---------------------------------------------------------------------------
# Central, local start
# ---------------------------------------------------------------------------
def central_start(dut, *, refresh=False):
    """Drive the Central through ENC_REQ ... START_ENC_RSP; stop before the end."""
    dut.host_start('enable_encryption', RAND, EDIV, LTK)
    dut.event_prepare()
    request = dut.lt_rx(Opcode.LL_ENC_REQ)
    assert request[1:9] == RAND and request[9:11] == EDIV.to_bytes(2, 'little')
    assert dut.data_paused() and dut.connection.llcp.deadline_for(
        dut.encryption.procedure
    )
    dut.lt_tx(enc_rsp())
    dut.event_done()
    assert encrypted(dut) == (False, False)
    dut.install_peer_cipher()
    # The Peripheral's START_ENC_REQ is sent unencrypted.
    dut.event_prepare()
    dut.lt_rx_empty()
    dut.lt_tx(pdu(Opcode.LL_START_ENC_REQ), encrypt=False)
    assert encrypted(dut) == (True, True)
    dut.lt_rx(Opcode.LL_START_ENC_RSP)
    dut.event_done()


def test_central_loc_start(central):
    """Verify the full Central local Encryption Start (5.1.3): data queued before the
    start stays paused through ENC_REQ/RSP and START_ENC_REQ, is released only after the
    encrypted START_ENC_RSP is acknowledged, and then flows encrypted both ways with the
    deadline cleared.
    """
    central.connection.enqueue_acl(False, b'before')
    central_start(central)
    # User data is still paused until the encrypted START_ENC_RSP arrives.
    assert central.data_paused()
    central.event_prepare()
    central.lt_tx(pdu(Opcode.LL_START_ENC_RSP))
    central.ut_rx(
        CHANGED, status=0, connection_handle=central.handle, encryption_enabled=ON
    )
    central.ut_rx_q_is_empty()
    assert not central.data_paused() and central.encryption.enabled
    assert central.connection.llcp.deadline_for(central.encryption.procedure) is None
    # Data now flows, encrypted, and the peer can read it.
    assert central.lt_rx_data().payload == b'before'
    central.tx_ack()
    central.lt_tx_data(b'reply')
    assert central.acl_received() == [b'reply']


@pytest.mark.parametrize(
    'response,status',
    [
        (reject_ind(KEY_MISSING), KEY_MISSING),
        (reject_ext_ind(Opcode.LL_ENC_REQ, KEY_MISSING), KEY_MISSING),
        (unknown_rsp(Opcode.LL_ENC_REQ), ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR),
    ],
    ids=['reject', 'reject-ext', 'unknown'],
)
def test_central_loc_start_refused(central, response, status):
    """Verify that when the peer refuses the Central's ENC_REQ, encryption is not
    enabled, data resumes unpaused and the link stays open, with the Host told the
    corresponding failure status (5.1.3). Runs for each refusal kind: LL_REJECT_IND,
    LL_REJECT_EXT_IND (both key missing) and LL_UNKNOWN_RSP (unsupported remote
    feature).
    """
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.event_prepare()
    central.lt_rx(Opcode.LL_ENC_REQ)
    central.lt_tx(response)
    central.event_done()
    central.ut_rx(CHANGED, status=status, encryption_enabled=OFF)
    central.ut_rx_q_is_empty()
    assert not central.data_paused() and not central.connection.closed
    assert encrypted(central) == (False, False)


def test_host_channel_map_waits_for_encryption(central):
    """Hold the Host classification until Encryption Start releases this ACL (6.B.5)."""
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.lt_rx(Opcode.LL_ENC_REQ)
    central.hci(
        hci.HCI_LE_Set_Host_Channel_Classification_Command((0x1F).to_bytes(5, 'little'))
    )
    assert central.controls.pending is None
    central.lt_tx(reject_ext_ind(Opcode.LL_ENC_REQ, KEY_MISSING))
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CHANNEL_MAP_IND)
    assert int.from_bytes(update[1:6], 'little') == 0x1F


def test_central_loc_start_refused_after_enc_rsp(central):
    """Verify that when the peer answers ENC_RSP but then rejects with key missing
    instead of START_ENC_REQ, the Central reports the failure and does not enable
    encryption (5.1.3).
    """
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.event_prepare()
    central.lt_rx(Opcode.LL_ENC_REQ)
    central.lt_tx(enc_rsp())
    central.event_done()
    # The Peripheral Host has no key: it rejects instead of START_ENC_REQ.
    central.event_prepare()
    central.lt_rx_empty()
    central.lt_tx(reject_ext_ind(Opcode.LL_ENC_REQ, KEY_MISSING))
    central.ut_rx(CHANGED, status=KEY_MISSING)
    assert encrypted(central) == (False, False)


def test_central_loc_start_timeout(central):
    """Verify that if the peer acknowledges LL_ENC_REQ but never responds, the procedure
    response timer (T_PRT) expires and the link is torn down (5.1.3, T_PRT).
    """
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.event_prepare()
    central.lt_rx(Opcode.LL_ENC_REQ)
    central.tx_ack()
    central.event_done()
    assert not central.expire_response_timer(early_us=1)
    assert central.elapse(1)
    central.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)


@pytest.mark.parametrize('opcode', [Opcode.LL_VERSION_IND, Opcode.LL_LENGTH_REQ])
def test_central_unexpected_pdu_during_start_closes_link(central, opcode):
    """Verify that once ENC_RSP is received, only START_ENC_REQ, TERMINATE_IND or
    rejects are legal; any other control PDU received in the START_REQ state terminates
    the link with a MIC failure reason (5.1.3). Runs for an unexpected LL_VERSION_IND
    and LL_LENGTH_REQ.
    """
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.event_prepare()
    central.lt_rx(Opcode.LL_ENC_REQ)
    central.lt_tx(enc_rsp())
    central.event_done()
    # START_REQ state: only START_ENC_REQ, TERMINATE_IND or rejects may follow.
    central.event_prepare()
    central.lt_tx(version_ind() if opcode == Opcode.LL_VERSION_IND else pdu(opcode))
    central.ut_rx(DISCONNECTED, reason=MIC_FAILURE)


def test_central_mic_failure_closes_link(central):
    """Verify that on an encrypted link, a received PDU whose MIC fails verification
    terminates the connection with a MIC failure and delivers nothing (5.1.3.2, Part E).
    """
    central.enable_encryption()
    wire = bytearray(central.peer_cipher.encrypt(LlId.START, b'tampered'))
    wire[-1] ^= 1
    header = LlId.START | (0x04 if central.connection.event.rx_nesn else 0)
    central.connection.accept(bytes([header, len(wire)]) + wire, True)
    assert central.connection.event.rx_nesn == 0
    central.ut_rx(DISCONNECTED, reason=MIC_FAILURE)
    assert central.acl_received() == []


def test_central_plaintext_on_encrypted_link_closes(central):
    """Verify that on an encrypted link a received plaintext data PDU is rejected as a
    MIC failure and the connection is terminated (5.1.3.2).
    """
    central.enable_encryption()
    central.lt_tx_data(b'plaintext', encrypt=False)
    central.ut_rx(DISCONNECTED, reason=MIC_FAILURE)


def test_central_host_admission(central):
    """Verify Host admission control: a second enable_encryption while one is
    outstanding, and a supply_key on the Central, are both refused with Command
    Disallowed (5.1.3).
    """
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.host_start(
        'enable_encryption', RAND, EDIV, LTK, status=ErrorCode.COMMAND_DISALLOWED_ERROR
    )
    assert central.host('supply_key', LTK) == ErrorCode.COMMAND_DISALLOWED_ERROR


def test_peripheral_cannot_start_encryption(peripheral):
    """Verify that a Host enable_encryption on a Peripheral is refused with Command
    Disallowed, since only the Central may start encryption (5.1.3).
    """
    peripheral.host_start(
        'enable_encryption', RAND, EDIV, LTK, status=ErrorCode.COMMAND_DISALLOWED_ERROR
    )


def test_encryption_state_is_per_connection(central):
    """Verify that enabling encryption on two connections stores each LTK independently
    and uses distinct encryption state objects, so one connection's key never leaks into
    another (5.1.3).
    """
    from tests.unit.helpers import add_connection

    second = add_connection(central.connection, 1)
    for value, key in ((central.connection, b'1' * 16), (second, b'2' * 16)):
        (status,) = central.hci(
            hci.HCI_LE_Enable_Encryption_Command(value.handle, bytes(8), 0, key)
        )
        assert status.status == ErrorCode.SUCCESS
        assert value.encryption.ltk == key
    assert central.encryption is not second.encryption
    assert len(central.connection.event.queue) == len(second.event.queue) == 1


# ---------------------------------------------------------------------------
# Central, local refresh (Encryption Pause)
# ---------------------------------------------------------------------------
def test_central_loc_refresh(central):
    """Verify Encryption Pause then restart (key refresh) on the Central (5.1.3): the
    PAUSE_ENC_REQ/RSP exchange turns encryption off on both sides, the restart is a full
    Encryption Start reported as Key Refresh Complete, and queued data is held until the
    refresh completes.
    """
    central.enable_encryption()
    central.connection.enqueue_acl(False, b'queued')
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.event_prepare()
    central.lt_rx(Opcode.LL_PAUSE_ENC_REQ)
    # Encrypted pause response from the peer turns encryption off on both sides.
    central.lt_tx(pdu(Opcode.LL_PAUSE_ENC_RSP))
    assert encrypted(central) == (False, False)
    central.lt_rx(Opcode.LL_PAUSE_ENC_RSP)
    central.tx_ack()
    central.event_done()
    # The restart is a full Encryption Start, reported as Key Refresh Complete.
    central_start_after_pause(central)
    central.ut_rx(REFRESHED, status=0, connection_handle=central.handle)
    central.ut_rx_q_is_empty()
    assert central.lt_rx_data().payload == b'queued'


def central_start_after_pause(dut):
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_ENC_REQ)
    dut.lt_tx(enc_rsp(bytes(8), bytes(4)))
    dut.install_peer_cipher()
    dut.lt_rx_empty()
    dut.lt_tx(pdu(Opcode.LL_START_ENC_REQ), encrypt=False)
    dut.lt_rx(Opcode.LL_START_ENC_RSP)
    dut.lt_tx(pdu(Opcode.LL_START_ENC_RSP))
    dut.event_done()


def test_central_loc_refresh_failure_closes_link(central):
    """Verify that when the restart after Encryption Pause is rejected with key missing,
    the Central reports the refresh failure and closes the link rather than resuming
    paused user data unencrypted (5.1.3).
    """
    central.enable_encryption()
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.event_prepare()
    central.lt_rx(Opcode.LL_PAUSE_ENC_REQ)
    central.lt_tx(pdu(Opcode.LL_PAUSE_ENC_RSP))
    central.lt_rx(Opcode.LL_PAUSE_ENC_RSP)
    central.tx_ack()
    central.lt_rx(Opcode.LL_ENC_REQ)
    central.lt_tx(reject_ind(KEY_MISSING))
    # Paused user data must never resume in plaintext after a failed refresh.
    central.ut_rx(REFRESHED, status=KEY_MISSING)
    central.ut_rx(DISCONNECTED, reason=KEY_MISSING)
    assert encrypted(central) == (False, False)


# ---------------------------------------------------------------------------
# Peripheral, remote start
# ---------------------------------------------------------------------------
def peripheral_key_request(dut, *, extended=False):
    dut.set_peer_features(
        int(LeFeatureMask.EXTENDED_REJECT_INDICATION) if extended else 0
    )
    dut.event_prepare()
    dut.lt_tx(enc_req(RAND, EDIV, bytes(range(8)), bytes(range(4))))
    dut.ut_rx(
        LTK_REQUEST,
        connection_handle=dut.handle,
        random_number=RAND,
        encryption_diversifier=EDIV,
    )
    dut.lt_rx(Opcode.LL_ENC_RSP)
    dut.tx_ack()
    dut.event_done()
    assert dut.encryption.state == State.KEY and dut.connection.llcp.deadline_for(
        dut.encryption.procedure
    )


def test_periph_rem_start(peripheral):
    """Verify the Peripheral remote Encryption Start (5.1.3): on ENC_REQ the Host is
    asked for the LTK, data is paused, and after the key is supplied the Peripheral
    sends START_ENC_REQ (RX becomes encrypted) and START_ENC_RSP, enabling encryption
    and resuming data.
    """
    peripheral.connection.enqueue_acl(False, b'before')
    peripheral_key_request(peripheral)
    assert_data_paused(peripheral)
    assert peripheral.host('supply_key', LTK) == ErrorCode.SUCCESS
    peripheral.install_peer_cipher()
    peripheral.event_prepare()
    peripheral.lt_rx(Opcode.LL_START_ENC_REQ)
    # From START_ENC_REQ transmission the Peripheral receives encrypted.
    assert encrypted(peripheral) == (False, True)
    peripheral.lt_tx(pdu(Opcode.LL_START_ENC_RSP))
    assert encrypted(peripheral) == (True, True)
    peripheral.ut_rx(CHANGED, status=0, encryption_enabled=ON)
    assert (
        not peripheral.data_paused()
        and peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure)
        is None
    )
    peripheral.lt_rx(Opcode.LL_START_ENC_RSP)
    first_wire = peripheral.radio.sent[-1][2]
    peripheral.lt_rx(Opcode.LL_START_ENC_RSP)
    assert peripheral.radio.sent[-1][2] == first_wire
    peripheral.tx_ack()
    peripheral.event_done()
    peripheral.ut_rx_q_is_empty()
    assert peripheral.lt_rx_data().payload == b'before'


@pytest.mark.parametrize('extended', [False, True], ids=['reject', 'reject-ext'])
def test_periph_rem_start_key_missing(peripheral, extended):
    """Verify that when the Host has no key for a peer-initiated start, the Peripheral
    rejects with key missing; ACL data stays paused until the rejection is acknowledged,
    then resumes with the link open and the response timer cleared (5.1.3.1). Runs for
    the plain and extended rejection forms.
    """
    peripheral_key_request(peripheral, extended=extended)
    peripheral.connection.enqueue_acl(False, b'queued')
    assert peripheral.host('supply_key', None) == ErrorCode.SUCCESS
    rejection = (
        reject_ext_ind(Opcode.LL_ENC_REQ, KEY_MISSING)
        if extended
        else reject_ind(KEY_MISSING)
    )
    peripheral.event_prepare()
    peripheral.lt_rx(rejection[0], rejection)
    # ACL stays paused until the rejection is acknowledged (5.1.3.1).
    assert peripheral.data_paused()
    peripheral.tx_ack()
    peripheral.event_done()
    assert not peripheral.data_paused() and not peripheral.connection.closed
    assert (
        peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure) is None
    )
    assert peripheral.lt_rx_data().payload == b'queued'
    peripheral.ut_rx_q_is_empty()


@pytest.mark.parametrize('peer_data', [b'', b'peer data'], ids=['empty', 'data'])
def test_periph_rem_key_missing_ack_may_carry_peer_data(peripheral, peer_data):
    """Verify that after a key-missing rejection, paused data is released only when a
    valid PDU actually acknowledges the rejection; a bad-CRC ack or non-acknowledging
    valid PDUs release nothing, and the releasing PDU's own payload is delivered to the
    Host (5.1.3.1). Runs with an empty and a non-empty releasing payload.
    """
    peripheral_key_request(peripheral)
    peripheral.host('supply_key', None)
    peripheral.event_prepare()
    peripheral.lt_rx(Opcode.LL_REJECT_IND)
    # A bad-CRC ACK, or valid packets that do not acknowledge, release nothing.
    peripheral.lt_tx_raw(LlId.CONTINUATION, b'', ack=True, valid_crc=False)
    peripheral.lt_tx_raw(LlId.START, bytes(28), ack=True)
    peripheral.lt_tx_raw(LlId.CONTINUATION, b'', ack=False)
    assert peripheral.data_paused()
    peripheral.lt_rx(Opcode.LL_REJECT_IND)
    peripheral.lt_tx_raw(LlId.START if peer_data else LlId.CONTINUATION, peer_data)
    assert not peripheral.data_paused() and not peripheral.connection.closed
    assert peripheral.acl_received() == ([peer_data] if peer_data else [])


@pytest.mark.parametrize('sent', [False, True], ids=['not-sent', 'not-acked'])
def test_periph_rem_key_missing_data_before_rejection_ack_closes(peripheral, sent):
    """Verify that while a key-missing rejection is still unacknowledged, a
    non-acknowledging data PDU from the peer is treated as a MIC failure and closes the
    link (5.1.3.1). Runs with the rejection not yet sent and sent but not acknowledged.
    """
    peripheral_key_request(peripheral)
    peripheral.host('supply_key', None)
    if sent:
        peripheral.lt_rx(Opcode.LL_REJECT_IND)
    peripheral.lt_tx_data(b'data', ack=False)
    peripheral.ut_rx(DISCONNECTED, reason=MIC_FAILURE)


def test_periph_rem_key_missing_rejection_keeps_response_timer(peripheral):
    """Verify that transmitting the key-missing REJECT_IND does not restart the
    procedure response timer, so T_PRT still expires on the original schedule and closes
    the link if the rejection goes unacknowledged (5.1.3.1, T_PRT).
    """
    peripheral_key_request(peripheral)
    peripheral.elapse(1000)
    peripheral.host('supply_key', None)
    deadline = peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure)
    peripheral.lt_rx(Opcode.LL_REJECT_IND)
    assert (
        peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure)
        == deadline
    )
    assert not peripheral.expire_response_timer(early_us=1)
    assert peripheral.elapse(1)
    peripheral.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)


def test_periph_rem_host_never_answers(peripheral):
    """Verify that when the Host never answers the LTK request for a peer-initiated
    start, the procedure response timer expires and closes the link (5.1.3, T_PRT).
    """
    peripheral_key_request(peripheral)
    assert peripheral.expire_response_timer()
    peripheral.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)


@pytest.mark.parametrize(
    'llid,payload',
    [(LlId.START, b'data'), (LlId.CONTROL, version_ind())],
    ids=['data', 'control'],
)
def test_periph_rem_no_new_traffic_while_key_pending(peripheral, llid, payload):
    """Verify that while the Peripheral is waiting for the Host's key, a new data or
    control PDU from the peer is a protocol violation that closes the link as a MIC
    failure and is never acknowledged (5.1.3.1). Runs for new data and a new control PDU
    (VERSION_IND).
    """
    peripheral_key_request(peripheral)
    rx_nesn = peripheral.connection.event.rx_nesn
    peripheral.lt_tx_raw(llid, payload)
    peripheral.ut_rx(DISCONNECTED, reason=MIC_FAILURE)
    # The offending PDU is never acknowledged.
    assert peripheral.connection.event.rx_nesn == rx_nesn


def test_periph_rem_terminate_allowed_while_key_pending(peripheral):
    """Verify that, unlike other new traffic, a peer TERMINATE_IND received while
    awaiting the key is honoured and tears down the link with the peer's reason
    (5.1.3.1, 5.1.6).
    """
    peripheral_key_request(peripheral)
    peripheral.lt_tx(
        pdu(Opcode.LL_TERMINATE_IND, ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR)
    )
    peripheral.lt_rx_empty()
    peripheral.ut_rx(
        DISCONNECTED, reason=ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR
    )


def test_periph_rem_second_enc_req_after_start_is_a_collision(peripheral):
    """Verify that once the Peripheral has sent START_ENC_REQ, a fresh ENC_REQ from the
    peer is refused as a same-procedure collision without leaving the START_RSP state
    (5.1.3, 5.3).
    """
    peripheral_key_request(peripheral)
    peripheral.host('supply_key', LTK)
    peripheral.install_peer_cipher()
    peripheral.lt_rx(Opcode.LL_START_ENC_REQ)
    # START_RSP state: a new ENC_REQ is refused as a same-procedure collision.
    peripheral.encryption.control(enc_req())
    assert peripheral.connection.event.queue[-1].payload == reject_ext_ind(
        Opcode.LL_ENC_REQ, PROCEDURE_COLLISION
    )
    assert peripheral.encryption.state == State.START_RSP


def test_periph_rem_enc_req_on_encrypted_link_closes(peripheral):
    """Verify that an ENC_REQ arriving in plaintext on an already encrypted link is a
    MIC failure and terminates the connection (5.1.3.2).
    """
    peripheral.enable_encryption()
    peripheral.lt_tx(enc_req())
    peripheral.ut_rx(DISCONNECTED, reason=MIC_FAILURE)


def test_periph_host_admission(peripheral):
    """Verify Host admission for supply_key on the Peripheral: it is refused with
    Command Disallowed when no key request is pending, and an unknown handle returns
    Unknown Connection Identifier (5.1.3).
    """
    assert peripheral.host('supply_key', LTK) == ErrorCode.COMMAND_DISALLOWED_ERROR
    unknown = peripheral.controller.le_procedures.ll.connections.supply_key(0x0EFF, LTK)
    assert unknown == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR


# ---------------------------------------------------------------------------
# Peripheral, remote refresh
# ---------------------------------------------------------------------------
def peripheral_pause(dut):
    dut.enable_encryption()
    dut.event_prepare()
    dut.lt_tx(pdu(Opcode.LL_PAUSE_ENC_REQ))
    dut.lt_rx(Opcode.LL_PAUSE_ENC_RSP)
    # After sending its (encrypted) response the Peripheral receives plaintext.
    assert encrypted(dut) == (True, False)
    dut.lt_tx(pdu(Opcode.LL_PAUSE_ENC_RSP))
    assert encrypted(dut) == (False, False)
    assert dut.encryption.state == State.RESTART
    dut.event_done()


def test_periph_rem_refresh(peripheral):
    """Verify the Peripheral remote key refresh (5.1.3): after the PAUSE_ENC_REQ/RSP
    pause, a new ENC_REQ drives a fresh key request and start, data is paused
    throughout, and the result is Key Refresh Complete.
    """
    peripheral_pause(peripheral)
    assert peripheral.data_paused()
    peripheral.event_prepare()
    peripheral.lt_tx(enc_req(RAND, EDIV))
    peripheral.ut_rx(LTK_REQUEST)
    peripheral.lt_rx(Opcode.LL_ENC_RSP)
    peripheral.host('supply_key', LTK)
    peripheral.install_peer_cipher()
    peripheral.tx_ack()
    peripheral.lt_rx(Opcode.LL_START_ENC_REQ)
    peripheral.lt_tx(pdu(Opcode.LL_START_ENC_RSP))
    peripheral.lt_rx(Opcode.LL_START_ENC_RSP)
    peripheral.tx_ack()
    peripheral.event_done()
    peripheral.ut_rx(REFRESHED, status=0)
    peripheral.ut_rx_q_is_empty()
    assert not peripheral.data_paused()


@pytest.mark.parametrize('acknowledged', [True, False], ids=['ack', 'timeout'])
def test_periph_rem_refresh_key_missing_terminates(peripheral, acknowledged):
    """Verify that after an Encryption Pause, a missing key for the refresh ends the
    link by sending TERMINATE_IND (not resuming plaintext), that the aborted encryption
    timer cannot pre-empt T_terminate, and that paused data never escapes (5.1.3,
    5.1.6). Runs with the termination acknowledged and with it timing out.
    """
    peripheral_pause(peripheral)
    peripheral.event_prepare()
    peripheral.lt_tx(enc_req())
    peripheral.ut_rx(LTK_REQUEST)
    peripheral.lt_rx(Opcode.LL_ENC_RSP)
    peripheral.tx_ack()
    procedure_deadline = peripheral.connection.llcp.deadline_for(
        peripheral.encryption.procedure
    )
    # Answer late, so the old T_PRT would expire before T_terminate does.
    peripheral.elapse(procedure_deadline - 500_000 - peripheral.radio.now_us)
    peripheral.connection.enqueue_acl(False, b'must not escape')
    peripheral.host('supply_key', None)
    # After a pause, a missing key ends the link via ACL Termination.
    termination = pdu(Opcode.LL_TERMINATE_IND, KEY_MISSING)
    peripheral.lt_rx(Opcode.LL_TERMINATE_IND, termination)
    assert (
        peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure) is None
    )
    # The aborted encryption timer cannot win against T_terminate.
    peripheral.elapse(procedure_deadline - peripheral.radio.now_us)
    assert not peripheral.connection.closed
    if acknowledged:
        peripheral.tx_ack()
    else:
        peripheral.elapse(
            peripheral.connection.termination_deadline_us - peripheral.radio.now_us
        )
    peripheral.ut_rx(DISCONNECTED, reason=KEY_MISSING)


# ---------------------------------------------------------------------------
# Delayed UNKNOWN_RSP for a Peripheral procedure sent before ENC_REQ (5.1.3.1)
# ---------------------------------------------------------------------------
def phy_then_enc_req(dut, *, extended=False):
    dut.set_peer_features(
        int(LeFeatureMask.EXTENDED_REJECT_INDICATION) if extended else 0
    )
    dut.host_start('request_phy', PHY_1M, PHY_1M, 0)
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_PHY_REQ)
    dut.lt_tx(enc_req())
    dut.ut_rx(LTK_REQUEST)


@pytest.mark.parametrize('wrong_page', [False, True])
def test_delayed_feature_unknown_rsp_survives_ignored_page(peripheral, wrong_page):
    """Retain the outstanding feature exchange during Encryption Start (Core Vol 6, Part
    B, 5.1.3.1 and 5.1.4.3).
    """
    peripheral.host_start('read_remote_features', pages=1)
    peripheral.event_prepare()
    peripheral.lt_rx(Opcode.LL_PERIPHERAL_FEATURE_REQ)
    peripheral.lt_tx(pdu(Opcode.LL_FEATURE_RSP, (1 << 63).to_bytes(8, 'little')))
    peripheral.lt_rx(Opcode.LL_FEATURE_EXT_REQ)
    if wrong_page:
        peripheral.lt_tx(pdu(Opcode.LL_FEATURE_EXT_RSP, 2, 2, bytes(24)))
        peripheral.ut_rx_q_is_empty()
    peripheral.lt_tx(enc_req())
    peripheral.ut_rx(LTK_REQUEST)
    peripheral.lt_rx(Opcode.LL_ENC_RSP)
    deadline = peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure)
    peripheral.lt_tx(unknown_rsp(Opcode.LL_FEATURE_EXT_REQ))
    peripheral.ut_rx(
        hci.HCI_LE_Read_All_Remote_Features_Complete_Event,
        status=ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR,
    )
    assert not peripheral.connection.closed
    assert (
        peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure)
        == deadline
    )
    peripheral.connection.enqueue_acl(False, b'queued')
    peripheral.host('supply_key', None)
    peripheral.lt_rx(Opcode.LL_REJECT_IND)
    peripheral.tx_ack()
    assert not peripheral.encryption.busy
    assert peripheral.lt_rx_data().payload == b'queued'


@pytest.mark.parametrize('extended', [False, True], ids=['reject', 'reject-ext'])
@pytest.mark.parametrize('when', ['before-enc-rsp', 'after-enc-rsp', 'after-unknown'])
def test_delayed_unknown_rsp_survives_key_rejection(peripheral, extended, when):
    """Verify that a PHY procedure started before ENC_REQ may be completed by a late
    UNKNOWN_RSP while encryption is being rejected for a missing key: the PHY completes
    as unsupported, the encryption response timer is untouched, the rejection is still
    sent, and paused data resumes without a stale PHY timer (5.1.3.1). Runs for
    plain/extended rejection and for supplying no key before ENC_RSP, after ENC_RSP, or
    after the UNKNOWN_RSP.
    """
    phy_then_enc_req(peripheral, extended=extended)
    peripheral.connection.enqueue_acl(False, b'queued')
    if when == 'before-enc-rsp':
        peripheral.host('supply_key', None)
    peripheral.lt_rx(Opcode.LL_ENC_RSP)
    if when == 'after-enc-rsp':
        peripheral.host('supply_key', None)
    deadline = peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure)
    # The Central acknowledges ENC_RSP while answering the earlier PHY_REQ.
    peripheral.lt_tx(unknown_rsp(Opcode.LL_PHY_REQ))
    assert not peripheral.connection.closed and peripheral.encryption.busy
    assert (
        peripheral.connection.llcp.deadline_for(peripheral.encryption.procedure)
        == deadline
    )
    peripheral.ut_rx(
        hci.HCI_LE_PHY_Update_Complete_Event,
        status=ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR,
    )
    assert not peripheral.controls.phy.phy_request
    if when == 'after-unknown':
        peripheral.host('supply_key', None)
    peripheral.lt_rx(Opcode.LL_REJECT_EXT_IND if extended else Opcode.LL_REJECT_IND)
    peripheral.tx_ack()
    assert not peripheral.encryption.busy
    assert peripheral.lt_rx_data().payload == b'queued'
    # No stale PHY timer survives.
    assert not peripheral.elapse(deadline + 1 - peripheral.radio.now_us)


@pytest.mark.parametrize(
    'invalid', ['not-sent', 'wrong-opcode', 'wrong-length', 'wrong-llid']
)
def test_delayed_unknown_rsp_exception_is_narrow(peripheral, invalid):
    """Verify that the narrow exception allowing a plaintext UNKNOWN_RSP after ENC_RSP
    is tightly scoped: anything but the exact UNKNOWN_RSP(PHY_REQ) on a control LLID
    after ENC_RSP is a MIC failure that closes the link (5.1.3.1). Runs for not-sent (no
    ENC_RSP yet), wrong opcode, wrong length and wrong LLID.
    """
    phy_then_enc_req(peripheral)
    peripheral.host('supply_key', None)
    if invalid != 'not-sent':
        # The exception only opens once ENC_RSP has been transmitted.
        peripheral.lt_rx(Opcode.LL_ENC_RSP)
    response = unknown_rsp(Opcode.LL_PHY_REQ)
    if invalid == 'wrong-opcode':
        response = unknown_rsp(Opcode.LL_VERSION_IND)
    elif invalid == 'wrong-length':
        response += b'\x00'
    llid = LlId.START if invalid == 'wrong-llid' else LlId.CONTROL
    peripheral.lt_tx_raw(llid, response, ack=False)
    peripheral.ut_rx(DISCONNECTED, reason=MIC_FAILURE)


@pytest.mark.parametrize('mode', ['plaintext', 'encrypted', 'bad-mic'])
def test_delayed_unknown_rsp_with_key_keeps_handshake(peripheral, mode):
    """Verify that, with the key supplied, a late UNKNOWN_RSP for the earlier PHY
    procedure completes that procedure without disturbing the encryption start
    handshake: plaintext before START_ENC_REQ and encrypted after both complete the PHY,
    while a bad-MIC copy closes the link and preserves the PHY request (5.1.3.1). Runs
    for plaintext, encrypted and bad-MIC delivery.
    """
    phy_then_enc_req(peripheral)
    peripheral.host('supply_key', LTK)
    peripheral.install_peer_cipher()
    peripheral.lt_rx(Opcode.LL_ENC_RSP)
    response = unknown_rsp(Opcode.LL_PHY_REQ)
    if mode == 'plaintext':
        peripheral.lt_tx(response, encrypt=False)
    else:
        peripheral.tx_ack()
        peripheral.lt_rx(Opcode.LL_START_ENC_REQ)
        if mode == 'encrypted':
            peripheral.lt_tx(response)
        else:
            header = LlId.CONTROL | 0x04
            wire = bytearray(peripheral.peer_cipher.encrypt(header, response))
            wire[-1] ^= 1
            peripheral.connection.accept(bytes([header, len(wire)]) + wire, True)
            peripheral.ut_rx(DISCONNECTED, reason=MIC_FAILURE)
            assert peripheral.controls.phy.phy_request
            return
    assert peripheral.encryption.state == State.START_RSP
    peripheral.ut_rx(hci.HCI_LE_PHY_Update_Complete_Event)
    assert not peripheral.controls.phy.phy_request
    assert peripheral.data_paused()


# ---------------------------------------------------------------------------
# Procedures queued during encryption
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'payload',
    [version_ind(), pdu(Opcode.LL_FEATURE_RSP, bytes(8)), pdu(Opcode.LL_PING_RSP)],
    ids=['version', 'feature', 'ping'],
)
def test_other_control_waits_for_encryption(central, payload):
    """Verify that a non-encryption control PDU queued while Encryption Start is in
    progress is held back until the encryption state leaves the pausing phase, then sent
    (5.1.3.1). Runs for VERSION_IND, FEATURE_RSP and PING_RSP.
    """
    central.host_start('enable_encryption', RAND, EDIV, LTK)
    central.connection.llcp.respond(payload)
    central.event_prepare()
    central.lt_rx(Opcode.LL_ENC_REQ)
    central.tx_ack()
    central.lt_rx_empty()
    central.lt_rx_q_is_empty()
    central.encryption.state = State.IDLE
    assert central.lt_rx() == payload


def test_phy_update_completes_before_encryption(central):
    """Verify that a fully completed PHY Update leaves no outstanding local exchange, so
    it cannot later authorize a delayed UNKNOWN_RSP exception against an encryption
    start (5.1.3.1).
    """
    central.host_start('request_phy', PHY_1M, PHY_1M, 0)
    central.event_prepare()
    central.lt_rx(Opcode.LL_PHY_REQ)
    central.lt_tx(phy_rsp(PHY_1M, PHY_1M))
    central.lt_rx(Opcode.LL_PHY_UPDATE_IND, phy_update_ind(0, 0, 0))
    central.tx_ack()
    central.ut_rx(hci.HCI_LE_PHY_Update_Complete_Event, status=0)
    # A completed exchange cannot later authorize a delayed UNKNOWN_RSP.
    assert not central.connection.llcp.local_procedure_busy


@pytest.mark.parametrize(
    'state,opcode',
    [
        (State.ENC_RSP, Opcode.LL_ENC_REQ),
        (State.KEY, Opcode.LL_ENC_RSP),
        (State.START_RSP, Opcode.LL_START_ENC_REQ),
        (State.START_RSP, Opcode.LL_START_ENC_RSP),
        (State.PAUSE_RSP, Opcode.LL_PAUSE_ENC_REQ),
        (State.PAUSE_ACK, Opcode.LL_PAUSE_ENC_RSP),
    ],
)
def test_queued_pdu_restarts_timer_but_retransmission_does_not(central, state, opcode):
    """Verify that enqueuing an encryption-handshake PDU sets the procedure response
    deadline to now + T_PRT, while resending the same PDU does not move that deadline
    (5.1.3, T_PRT). Runs over each (state, opcode) pair of the encryption handshake.
    """
    encryption = central.encryption
    encryption.state = state
    central.elapse(100)
    encryption._send(opcode)
    deadline = central.connection.llcp.deadline_for(encryption.procedure)
    assert deadline == central.radio.now_us + 40_000_000
    central.elapse(100)
    encryption.sent(bytes([opcode]))
    encryption.sent(bytes([opcode]))
    assert central.connection.llcp.deadline_for(encryption.procedure) == deadline


# ---------------------------------------------------------------------------
# LE Ping and Authenticated Payload Timeout
# ---------------------------------------------------------------------------
def ping_reserve(dut):
    parameters = dut.connection.parameters
    return 2 * parameters.interval * LL_CONN_INTERVAL_UNIT_US * (parameters.latency + 1)


def test_ping_loc_before_authenticated_payload_timeout(central):
    """Verify that on an encrypted link an LE Ping is scheduled one ping reserve before
    the Authenticated Payload Timeout. LL_PING_RSP completes the procedure and its valid
    MIC restarts the payload timer (5.1.8, 5.2, 5.4).
    """
    central.enable_encryption()
    timeout = central.encryption.auth_timeout_us
    assert central.encryption.next_deadline_us == timeout - ping_reserve(central)
    assert not central.elapse(timeout - ping_reserve(central) - 1)
    central.lt_rx_q_is_empty()
    central.elapse(1)
    assert central.connection.llcp.response_deadline_us == (
        central.radio.now_us + LL_RESPONSE_TIMEOUT_US
    )
    central.event_prepare()
    central.lt_rx(Opcode.LL_PING_REQ)
    central.lt_tx(pdu(Opcode.LL_PING_RSP))
    central.event_done()
    assert central.connection.llcp.response_deadline_us is None
    assert not central.encryption.ping_pending
    assert central.encryption.next_deadline_us == (
        central.radio.now_us + timeout - ping_reserve(central)
    )
    central.ut_rx_q_is_empty()


def test_ping_unanswered_reports_timeout_and_keeps_link(central):
    """Verify that when a sent LL_PING_REQ is not answered, the Authenticated Payload
    Timeout Expired event is reported to the Host but the link is kept open (5.1.8,
    5.4).
    """
    central.enable_encryption()
    central.expire_response_timer()
    central.event_prepare()
    central.lt_rx(Opcode.LL_PING_REQ)
    central.tx_ack()
    central.event_done()
    central.expire_response_timer()
    central.ut_rx(
        hci.HCI_Authenticated_Payload_Timeout_Expired_Event,
        connection_handle=central.handle,
    )
    assert not central.connection.closed and central.encryption.ping_pending
    deadline = central.connection.llcp.response_deadline_us
    assert central.elapse(deadline - central.radio.now_us)
    central.ut_rx(
        hci.HCI_Disconnection_Complete_Event,
        reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR,
    )


@pytest.mark.parametrize('encrypt', [True, False], ids=['encrypted', 'plain'])
def test_ping_rem(peripheral, encrypt):
    """Verify that the Peripheral answers a received LL_PING_REQ with LL_PING_RSP and
    surfaces nothing to the Host (5.1.8). Runs on an encrypted and an unencrypted link.
    """
    if encrypt:
        peripheral.enable_encryption()
    peripheral.event_prepare()
    peripheral.lt_tx(pdu(Opcode.LL_PING_REQ))
    peripheral.lt_rx(Opcode.LL_PING_RSP)
    peripheral.tx_ack()
    peripheral.event_done()
    peripheral.ut_rx_q_is_empty()


def test_unencrypted_link_has_no_ping(central):
    """Verify that on an unencrypted link there is no Authenticated Payload Timeout, so
    no ping is ever scheduled regardless of elapsed time (5.1.8, 5.4).
    """
    assert central.encryption.next_deadline_us is None
    assert not central.elapse(10 * central.encryption.auth_timeout_us)


def test_authenticated_timeout_host_command(central):
    """Verify the Host command to set the Authenticated Payload Timeout: a valid value
    is stored, zero is rejected as an invalid parameter, and an unknown handle is
    rejected (5.4, Vol 4, Part E, 7.3.94).
    """
    assert central.host('set_authenticated_timeout', 2_000_000) == ErrorCode.SUCCESS
    assert central.encryption.auth_timeout_us == 2_000_000
    assert (
        central.host('set_authenticated_timeout', 0)
        == ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
    )
    assert (
        central.controller.le_procedures.ll.connections.set_authenticated_timeout(
            0x0EFF, 1
        )
        == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
    )


def test_writing_authenticated_timeout_restarts_timer_on_subrated_link(peripheral):
    """Verify a new timeout starts at the HCI write on an encrypted connection (Core Vol
    6, Part B, 5.4).
    """
    peripheral.set_parameters(interval=8)
    peripheral.enable_encryption()
    peripheral.lt_tx(pdu(Opcode.LL_SUBRATE_IND, pack('<5H', 3, 0, 2, 0, 100)))
    peripheral.lt_rx_empty()
    peripheral.ut_rx(hci.HCI_LE_Subrate_Change_Event, subrate_factor=3)
    assert not peripheral.elapse(100_000)
    written_at = peripheral.radio.now_us
    command = hci.HCI_Write_Authenticated_Payload_Timeout_Command(peripheral.handle, 9)
    peripheral.hci(command)
    result = peripheral.ut_rx(
        hci.HCI_Command_Complete_Event, command_opcode=command.op_code
    )
    assert result.return_parameters.status == ErrorCode.SUCCESS

    assert not peripheral.elapse(0)
    assert not peripheral.elapse(0)
    peripheral.ut_rx_q_is_empty()
    assert not peripheral.elapse(45_000)
    peripheral.lt_rx(Opcode.LL_PING_REQ)
    elapsed = peripheral.radio.now_us - written_at
    assert not peripheral.elapse(89_999 - elapsed)
    peripheral.ut_rx_q_is_empty()
    assert not peripheral.elapse(1)
    peripheral.ut_rx(
        hci.HCI_Authenticated_Payload_Timeout_Expired_Event,
        connection_handle=peripheral.handle,
    )


def test_unsolicited_ping_rsp_is_ignored(central):
    """Verify that a PING_RSP received without a pending ping is dropped without
    affecting the Host (5.1.8).
    """
    central.lt_tx(pdu(Opcode.LL_PING_RSP))
    central.run_events(1)
    central.ut_rx_q_is_empty()


def test_unexpected_encryption_reject_is_answered_unknown(central):
    """Verify that a REJECT_EXT_IND for ENC_REQ arriving when no encryption procedure is
    outstanding is treated as an unexpected PDU and answered with LL_UNKNOWN_RSP, like
    Zephyr's ctrl_invalid (2.4.2).
    """
    # Like Zephyr's ctrl_invalid: an unexpected PDU gets LL_UNKNOWN_RSP.
    central.lt_tx(reject_ext_ind(Opcode.LL_ENC_REQ, PROCEDURE_COLLISION))
    central.lt_rx(Opcode.LL_UNKNOWN_RSP, unknown_rsp(Opcode.LL_REJECT_EXT_IND))
    central.ut_rx_q_is_empty()
    assert not central.encryption.busy


# ---------------------------------------------------------------------------
# Retransmissions across RX security transitions (Part E, 2; 5.1.3.2)
# ---------------------------------------------------------------------------
def test_duplicate_pause_req_survives_rx_mode_switch(peripheral):
    """Verify that when a retransmitted PAUSE_ENC_REQ arrives after the Peripheral's RX
    has switched to plaintext, the duplicate is recognised from the cached snapshot and
    decrypted without advancing the RX counter or closing the link (5.1.3.2, Part E).
    """
    peripheral.enable_encryption()
    peripheral.lt_tx(pdu(Opcode.LL_PAUSE_ENC_REQ))
    peripheral.lt_rx(Opcode.LL_PAUSE_ENC_RSP)
    assert encrypted(peripheral) == (True, False)
    counter = peripheral.connection.packet_security.cipher.rx_counter
    # Same bytes retried: recognised from the cached snapshot, no new counter.
    header, wire, plaintext, _ = peripheral.connection.packet_security.last_received
    assert (
        peripheral.connection.llcp.receive(ReceiveContext(header, wire, duplicate=True))
        == plaintext
    )
    assert not peripheral.connection.closed
    assert peripheral.connection.packet_security.cipher.rx_counter == counter
    assert plaintext == pdu(Opcode.LL_PAUSE_ENC_REQ)


def test_duplicate_authenticated_pdu_refreshes_payload_timer(central):
    """A duplicate authenticated PDU refreshes the payload timer, not delivery."""
    central.enable_encryption()
    central.lt_tx_data(b'first')
    central.acl_received()
    central.elapse(1000)
    header, wire, _, _ = central.connection.packet_security.last_received
    central.connection.accept(bytes([header, len(wire)]) + wire, True)
    assert central.encryption.last_authenticated_us == central.radio.now_us
    assert central.acl_received() == []


def test_plaintext_duplicate_cannot_pass_as_encrypted(central):
    """Verify that a plaintext PDU received before encryption, if replayed after
    encryption has been enabled, cannot be accepted as encrypted: it fails the MIC check
    and closes the link (5.1.3.2).
    """
    central.lt_tx_data(b'plain')
    central.acl_received()
    snapshot = central.connection.packet_security.last_received
    central.enable_encryption()
    # The key switch happened mid-retry: the plaintext snapshot is still cached.
    central.connection.packet_security.last_received = snapshot
    header, wire, _, _ = snapshot
    central.connection.accept(bytes([header, len(wire)]) + wire, True)
    central.ut_rx(DISCONNECTED, reason=MIC_FAILURE)


@pytest.mark.parametrize('fatal', [False, True])
def test_resolved_peer_encryption_failure_discards_private_addresses(central, fatal):
    """Verify that when encryption fails on a connection whose peer was resolved, the
    Controller discards the local and peer RPAs for that resolving-list entry, because a
    wrong IRK can resolve a peer by accident, while the connection keeps its original
    address metadata (Vol 6, Part B, 4.7). Covers ordinary key rejection and fatal MIC
    termination.
    """
    privacy = central.link.privacy
    identity = central.connection.peer
    assert privacy.add(identity, bytes(range(16)), bytes(range(16, 32))) == 0
    old_local = privacy.local_address(2, hci.Address.ANY, identity)
    old_peer = privacy.read_rpa(identity, local=False)[1]
    central.connection.local_rpa = old_local
    central.connection.peer_rpa = old_peer
    if fatal:
        central.connection.complete(MIC_FAILURE)
    else:
        central.connection.encryption.finish(KEY_MISSING)
    assert privacy.read_rpa(identity, local=True)[1] != old_local
    assert privacy.read_rpa(identity, local=False)[1] != old_peer
    assert central.connection.local_rpa == old_local
    assert central.connection.peer_rpa == old_peer
