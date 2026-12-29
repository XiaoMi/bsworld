# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Feature Exchange and Version Exchange (Core Vol 6, Part B, 5.1.4, 5.1.5).

Matrix: {Central, Peripheral} x {local, remote} x {answered, cached, unknown,
rejected, timeout, disconnect, collision}. Scenarios drive the LLCP harness
(llcp/harness.py); collisions with other procedures live in collision_test.py.
"""

import struct
from dataclasses import replace

import pytest

from bscontroller.linklayer.features import LeFeatureMask
from tests.unit.linklayer.llcp.harness import (
    CENTRAL,
    PERIPHERAL,
    PROCEDURE_COLLISION,
    ROLES,
    ErrorCode,
    Opcode,
    feature,
    hci,
    reject_ext_ind,
    reject_ind,
    unknown_rsp,
    version_ind,
)

FEATURES_DONE = hci.HCI_LE_Read_Remote_Features_Complete_Event
VERSION_DONE = hci.HCI_Read_Remote_Version_Information_Complete_Event
DISCONNECTED = hci.HCI_Disconnection_Complete_Event
PEER_FEATURES = int(
    LeFeatureMask.LE_ENCRYPTION
    | LeFeatureMask.LE_2M_PHY
    | LeFeatureMask.CONNECTION_PARAMETERS_REQUEST_PROCEDURE
    | LeFeatureMask.LE_DATA_PACKET_LENGTH_EXTENSION
)


# Core Vol 6, Part B, 5.1.4 and Table 4.9: legacy feature PDUs
# carry eight octets, with HCI-only page-zero bits cleared.
FEATURE_PAGE_ZERO_SIZE = 8
FEATURE_PAGE_ZERO_MASK = (1 << (8 * FEATURE_PAGE_ZERO_SIZE)) - 1
HCI_ONLY_PAGE_ZERO_FEATURES = (1 << 27) | (1 << 42) | (1 << 48)


def request_opcode(role):
    return (
        Opcode.LL_FEATURE_REQ if role == CENTRAL else Opcode.LL_PERIPHERAL_FEATURE_REQ
    )


def le_features(event):
    return int.from_bytes(event.le_features, 'little')


def local_page_zero(dut):
    return dut.link.features & FEATURE_PAGE_ZERO_MASK & ~HCI_ONLY_PAGE_ZERO_FEATURES


# ---------------------------------------------------------------------------
# Feature Exchange, local
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('role', ROLES)
def test_extended_feature_wrong_page_keeps_exchange(iut, role):
    """Preserve LLCP response ownership when ignoring a mismatched page (Core Vol 6,
    Part B, 5.1.4.3).
    """
    dut = iut(role)
    dut.host_start('read_remote_features', pages=1)
    dut.event_prepare()
    dut.lt_rx(request_opcode(role))
    dut.lt_tx(feature(Opcode.LL_FEATURE_RSP, 1 << 63))
    dut.lt_rx(Opcode.LL_FEATURE_EXT_REQ)
    dut.lt_tx(bytes([Opcode.LL_FEATURE_EXT_RSP, 2, 2]) + bytes(24))
    dut.ut_rx_q_is_empty()
    dut.lt_rx_q_is_empty()
    dut.lt_tx(bytes([Opcode.LL_FEATURE_EXT_RSP, 1, 1]) + b'\x01' + bytes(23))
    dut.ut_rx(
        hci.HCI_LE_Read_All_Remote_Features_Complete_Event,
        status=ErrorCode.SUCCESS,
        max_remote_page=1,
        max_valid_page=1,
        le_features=(1 << 63).to_bytes(8, 'little') + b'\x01' + bytes(239),
    )
    assert not dut.controls.features.pending


@pytest.mark.parametrize('role', ROLES)
def test_feature_loc(iut, role):
    """Verify that a Host-initiated Feature Exchange sends the role's request carrying
    the local features, reports the peer features to the Host, and answers a second
    request from the cache without new air traffic (Vol 6, Part B, 5.1.4), for both
    roles.
    """
    dut = iut(role)
    dut.host_start('read_remote_features')
    dut.event_prepare()
    sent = dut.lt_rx(request_opcode(role))
    assert sent[1:] == local_page_zero(dut).to_bytes(FEATURE_PAGE_ZERO_SIZE, 'little')
    dut.lt_tx(feature(Opcode.LL_FEATURE_RSP, PEER_FEATURES))
    dut.event_done()
    event = dut.ut_rx(FEATURES_DONE, status=0, connection_handle=dut.handle)
    assert le_features(event) == PEER_FEATURES
    dut.ut_rx_q_is_empty()
    assert (
        not dut.controls.features.pending
        and dut.connection.llcp.response_deadline_us is None
    )
    # The second request is served from the cache, without air traffic.
    dut.host_start('read_remote_features')
    dut.ut_rx(FEATURES_DONE, status=0)
    dut.lt_rx_q_is_empty()


@pytest.mark.parametrize('role', ROLES)
def test_feature_loc_busy(iut, role):
    """A second Feature Exchange while one is outstanding is disallowed."""
    dut = iut(role)
    dut.host_start('read_remote_features')
    dut.host_start('read_remote_features', status=ErrorCode.COMMAND_DISALLOWED_ERROR)
    assert len(dut.connection.event.queue) == 1


@pytest.mark.parametrize(
    'response,status',
    [
        (None, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR),
        ('reject', ErrorCode.UNSUPPORTED_LMP_OR_LL_PARAMETER_VALUE_ERROR),
        ('reject-ext', PROCEDURE_COLLISION),
    ],
    ids=['unknown', 'reject', 'reject-ext'],
)
@pytest.mark.parametrize('role', ROLES)
def test_feature_loc_refused(iut, role, response, status):
    """Verify that each refusal of the role's FEATURE_REQ completes the procedure with
    the matching status and never answers an UNKNOWN_RSP with another UNKNOWN_RSP, for
    each refusal kind (unknown, reject, reject-ext) and both roles.
    """
    dut = iut(role)
    opcode = request_opcode(role)
    dut.host_start('read_remote_features')
    dut.event_prepare()
    dut.lt_rx(opcode)
    if response is None:
        dut.lt_tx(unknown_rsp(opcode))
    elif response == 'reject':
        dut.lt_tx(reject_ind(status))
    else:
        dut.lt_tx(reject_ext_ind(opcode, status))
    dut.event_done()
    dut.ut_rx(FEATURES_DONE, status=status)
    dut.ut_rx_q_is_empty()
    # UNKNOWN_RSP is never answered with another UNKNOWN_RSP.
    dut.lt_rx_q_is_empty()
    assert not dut.controls.features.pending


@pytest.mark.parametrize('role', ROLES)
def test_feature_loc_timeout(iut, role):
    """A response timeout completes the exchange, then disconnects, exactly once."""
    dut = iut(role)
    dut.host_start('read_remote_features')
    dut.event_prepare()
    dut.lt_rx(request_opcode(role))
    dut.tx_ack()
    dut.event_done()
    assert not dut.expire_response_timer(early_us=1)
    assert dut.elapse(1)
    # Completion precedes the disconnection, and is reported exactly once.
    dut.ut_rx(FEATURES_DONE, status=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)
    dut.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)
    dut.ut_rx_q_is_empty()


@pytest.mark.parametrize('role', ROLES)
def test_feature_loc_disconnect(iut, role):
    """A disconnection during the exchange completes it then disconnects."""
    dut = iut(role)
    dut.host_start('read_remote_features')
    dut.connection.complete(ErrorCode.CONNECTION_TIMEOUT_ERROR)
    dut.ut_rx(FEATURES_DONE, status=ErrorCode.CONNECTION_TIMEOUT_ERROR)
    dut.ut_rx(DISCONNECTED, reason=ErrorCode.CONNECTION_TIMEOUT_ERROR)
    dut.ut_rx_q_is_empty()


@pytest.mark.parametrize('role', ROLES)
def test_feature_loc_wrong_length_response_is_unknown(iut, role):
    """A wrong-length FEATURE_RSP is answered with UNKNOWN_RSP."""
    dut = iut(role)
    dut.host_start('read_remote_features')
    dut.event_prepare()
    dut.lt_rx(request_opcode(role))
    dut.lt_tx(bytes([Opcode.LL_FEATURE_RSP]) + bytes(4))
    dut.event_done()
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_UNKNOWN_RSP, unknown_rsp(Opcode.LL_FEATURE_RSP))
    assert dut.controls.features.pending
    dut.ut_rx_q_is_empty()


def test_feature_loc_after_peer_already_exchanged(central):
    """A Host request after a peer exchange is served from the cache."""
    central.event_prepare()
    central.lt_tx(feature(Opcode.LL_PERIPHERAL_FEATURE_REQ, PEER_FEATURES))
    central.event_done()
    central.event_prepare()
    central.lt_rx(Opcode.LL_FEATURE_RSP)
    central.tx_ack()
    central.event_done()
    central.host_start('read_remote_features')
    event = central.ut_rx(FEATURES_DONE, status=0)
    assert le_features(event) == PEER_FEATURES
    central.lt_rx_q_is_empty()


# ---------------------------------------------------------------------------
# Feature Exchange, remote
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('role', ROLES)
def test_feature_rem(iut, role):
    """Verify that a peer-initiated request is answered with a FEATURE_RSP whose octet 0
    is the intersection of local and peer features while higher octets stay local, and
    that the full peer feature set is cached (Vol 6, Part B, 5.1.4.1, 5.1.4.2), for both
    roles.
    """
    dut = iut(role)
    # The peer sends the request that is legal for its own role.
    opcode = request_opcode(PERIPHERAL if role == CENTRAL else CENTRAL)
    peer = PEER_FEATURES | 0xFF00_0000_0000_0000
    dut.event_prepare()
    dut.lt_tx(feature(opcode, peer))
    dut.event_done()
    dut.event_prepare()
    response = dut.lt_rx(Opcode.LL_FEATURE_RSP)
    assert len(response[1:]) == FEATURE_PAGE_ZERO_SIZE
    features = int.from_bytes(response[1:], 'little')
    # Octet 0 is the intersection; higher octets are local (5.1.4.1, 5.1.4.2).
    assert features & 0xFF == local_page_zero(dut) & peer & 0xFF
    assert features & ~0xFF == local_page_zero(dut) & ~0xFF
    dut.tx_ack()
    dut.event_done()
    assert dut.connection.peer_features == peer
    dut.ut_rx_q_is_empty()


@pytest.mark.parametrize('role', ROLES)
def test_feature_rem_wrong_role_request_is_unknown(iut, role):
    """A request opcode illegal for the peer's role is answered UNKNOWN_RSP."""
    dut = iut(role)
    opcode = request_opcode(role)
    dut.event_prepare()
    dut.lt_tx(feature(opcode, PEER_FEATURES))
    dut.event_done()
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_UNKNOWN_RSP, unknown_rsp(opcode))
    assert dut.connection.peer_features is None


@pytest.mark.parametrize('role', ROLES)
def test_feature_unsolicited_response_is_cached_silently(iut, role):
    """An unsolicited FEATURE_RSP is cached without any reply or Host event."""
    dut = iut(role)
    dut.event_prepare()
    dut.lt_tx(feature(Opcode.LL_FEATURE_RSP, PEER_FEATURES))
    dut.event_done()
    dut.run_events(1)
    dut.ut_rx_q_is_empty()
    assert dut.connection.peer_features == PEER_FEATURES


@pytest.mark.parametrize('role', ROLES)
def test_feature_collision_loc_and_rem(iut, role):
    """Verify that when the peer's own feature request collides with the IUT's
    outstanding one, the IUT answers the peer first yet still keeps and completes its
    own request on the following event, for both roles.
    """
    dut = iut(role)
    dut.host_start('read_remote_features')
    # The peer's own request arrives before ours is answered.
    peer_opcode = request_opcode(PERIPHERAL if role == CENTRAL else CENTRAL)
    dut.event_prepare()
    dut.lt_tx(feature(peer_opcode, PEER_FEATURES), ack=False)
    # Both the response and our request are queued; the response is prioritized.
    dut.lt_rx(Opcode.LL_FEATURE_RSP)
    dut.tx_ack()
    dut.event_done()
    # Peer features learned from its request do not finish our own request.
    assert dut.controls.features.pending
    dut.event_prepare()
    dut.lt_rx(request_opcode(role))
    dut.lt_tx(feature(Opcode.LL_FEATURE_RSP, PEER_FEATURES))
    dut.event_done()
    dut.ut_rx(FEATURES_DONE, status=0)
    dut.ut_rx_q_is_empty()


# ---------------------------------------------------------------------------
# Version Exchange
# ---------------------------------------------------------------------------
def configure_version(dut):
    controller = dut.controller
    controller.config = replace(
        controller.config,
        lmp_version=hci.SpecificationVersion.BLUETOOTH_CORE_5_4,
        manufacturer=0x0059,
        lmp_subversion=0x1234,
    )
    return struct.pack('<BHH', controller.config.lmp_version, 0x0059, 0x1234)


@pytest.mark.parametrize('role', ROLES)
def test_version_loc(iut, role):
    """Verify that a Host-initiated Version Exchange sends the local VERSION_IND once,
    reports the peer's version tuple, refuses a concurrent second request, and later
    answers from the cache (Vol 6, Part B, 5.1.5), for both roles.
    """
    dut = iut(role)
    local = configure_version(dut)
    dut.host_start('read_remote_version')
    dut.host_start('read_remote_version', status=ErrorCode.COMMAND_DISALLOWED_ERROR)
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_VERSION_IND, bytes([Opcode.LL_VERSION_IND]) + local)
    dut.lt_tx(version_ind(9, 0x1234, 0x5678))
    dut.event_done()
    dut.ut_rx(
        VERSION_DONE, status=0, version=9, manufacturer_name=0x1234, subversion=0x5678
    )
    dut.ut_rx_q_is_empty()
    # Our VERSION_IND is sent at most once per connection.
    dut.run_events(1)
    # A later request completes from the cache.
    dut.host_start('read_remote_version')
    dut.ut_rx(VERSION_DONE, status=0, version=9)
    dut.lt_rx_q_is_empty()


@pytest.mark.parametrize('role', ROLES)
def test_version_rem(iut, role):
    """Verify that a peer-initiated VERSION_IND is answered with exactly one local
    VERSION_IND, is not reported to the Host, and that a repeated peer indication is
    ignored while the first tuple is kept, for both roles.
    """
    dut = iut(role)
    local = configure_version(dut)
    dut.event_prepare()
    dut.lt_tx(version_ind(9, 1, 1))
    dut.event_done()
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_VERSION_IND, bytes([Opcode.LL_VERSION_IND]) + local)
    dut.tx_ack()
    dut.event_done()
    # A remote exchange is not reported to the Host.
    dut.ut_rx_q_is_empty()
    # A repeated peer indication is ignored: no second reply, first tuple kept.
    dut.event_prepare()
    dut.lt_tx(version_ind(0, 0, 0))
    dut.event_done()
    dut.run_events(1)
    assert dut.controls.peer_version == (9, 1, 1)
    # The reply was not tracked as a local request awaiting an answer.
    assert not dut.connection.llcp.local_procedure_busy


@pytest.mark.parametrize('role', ROLES)
def test_version_collision_loc_and_rem(iut, role):
    """A single local VERSION_IND answers a collision in both directions."""
    dut = iut(role)
    configure_version(dut)
    dut.host_start('read_remote_version')
    # The peer's indication arrives before ours is transmitted.
    dut.event_prepare()
    dut.lt_tx(version_ind(9, 2, 3))
    dut.ut_rx(VERSION_DONE, status=0, manufacturer_name=2, subversion=3)
    # Only one local indication exists, which answers both directions.
    dut.lt_rx(Opcode.LL_VERSION_IND)
    dut.tx_ack()
    dut.event_done()
    dut.run_events(1)
    dut.ut_rx_q_is_empty()


@pytest.mark.parametrize('role', ROLES)
def test_version_loc_timeout(iut, role):
    """A Version Exchange response timeout completes then disconnects."""
    dut = iut(role)
    dut.host_start('read_remote_version')
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_VERSION_IND)
    dut.tx_ack()
    dut.event_done()
    assert dut.expire_response_timer()
    dut.ut_rx(VERSION_DONE, status=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)
    dut.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)
    dut.ut_rx_q_is_empty()


@pytest.mark.parametrize('role', ROLES)
def test_version_loc_disconnect_reports_only_disconnection(iut, role):
    """A disconnection during a Version Exchange reports only the disconnection."""
    dut = iut(role)
    dut.host_start('read_remote_version')
    dut.connection.complete(ErrorCode.CONNECTION_TIMEOUT_ERROR)
    dut.ut_rx(DISCONNECTED, reason=ErrorCode.CONNECTION_TIMEOUT_ERROR)
    dut.ut_rx_q_is_empty()
    assert not dut.controls.version_request


def test_version_timer_starts_after_feature_exchange(central):
    """A queued Version Exchange gets a full timeout after Feature Exchange."""
    central.host_start('read_remote_features')
    first = central.connection.llcp.deadline_for(central.controls.features.context)
    central.elapse(1000)
    central.host_start('read_remote_version')
    assert central.controls.version_deadline_us is None
    assert central.connection.llcp.response_deadline_us == first
    central.controls.features.finish(ErrorCode.SUCCESS)
    central.elapse(1000)
    central.event_prepare()
    assert central.controls.version_deadline_us == first + 2000
    assert central.connection.llcp.response_deadline_us == first + 2000


@pytest.mark.parametrize('role', ROLES)
def test_version_wrong_length_is_unknown(iut, role):
    """A wrong-length VERSION_IND is answered with UNKNOWN_RSP."""
    dut = iut(role)
    dut.event_prepare()
    dut.lt_tx(bytes([Opcode.LL_VERSION_IND, 9]))
    dut.event_done()
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_UNKNOWN_RSP, unknown_rsp(Opcode.LL_VERSION_IND))
    assert dut.controls.peer_version is None


@pytest.mark.parametrize('operation', ['features', 'version'])
def test_cached_completion_follows_command_status(central, operation):
    """A cached read completes right after its Command Status."""
    if operation == 'features':
        central.set_peer_features(0)
        command = hci.HCI_LE_Read_Remote_Features_Command(central.handle)
        event_type = FEATURES_DONE
    else:
        central.controls.peer_version = (9, 1, 1)
        command = hci.HCI_Read_Remote_Version_Information_Command(central.handle)
        event_type = VERSION_DONE
    events = central.hci(command)
    assert isinstance(events[0], hci.HCI_Command_Status_Event)
    assert events[0].status == ErrorCode.SUCCESS
    assert isinstance(events[1], event_type)


@pytest.mark.parametrize('method', ['read_remote_features', 'read_remote_version'])
def test_unknown_handle(central, method):
    """A remote features or version read on an unknown handle is refused."""
    status = getattr(central.controller.le_procedures.ll.connections, method)(0x0EFF)
    assert status == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('local', [True, False])
def test_hci_only_features_are_never_sent_in_acl_exchange(iut, role, local):
    """Verify that feature bits 27, 42 and 48, which have Send to Peer = N, stay zero in
    both the initiating request and the LL_FEATURE_RSP, for both roles (Vol 6, Part B,
    Table 4.9).
    """
    dut = iut(role)
    excluded = HCI_ONLY_PAGE_ZERO_FEATURES
    baseline = local_page_zero(dut)
    dut.link.features |= excluded
    if local:
        dut.host_start('read_remote_features')
    else:
        dut.lt_tx(
            feature(request_opcode(PERIPHERAL if role == CENTRAL else CENTRAL), 0)
        )
    dut.event_prepare()
    sent = dut.lt_rx(request_opcode(role) if local else Opcode.LL_FEATURE_RSP)
    expected = baseline if local else baseline & ~0xFF
    assert sent[1:] == expected.to_bytes(FEATURE_PAGE_ZERO_SIZE, 'little')
