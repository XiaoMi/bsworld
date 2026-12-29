# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Connection Update and Connection Parameters Request (Core Vol 6, Part B, 5.1.1,
5.1.7).

Matrix: {Central, Peripheral} x {local, remote} x {accept, Host reject, peer
reject, unsupported fallback, invalid, timeout, instant handling}. Scenarios
drive the LLCP harness (llcp/harness.py); a final section unit-tests the pure
parameter-selection policy functions. Collisions with other procedures live in
collision_test.py.
"""

import pytest

from bscontroller.linklayer import (
    LL_CONN_INTERVAL_UNIT_US,
    LL_EVENT_COUNTER_MASK,
    LL_SUPERVISION_TIMEOUT_UNIT_US,
)
from bscontroller.linklayer.connection_parameters import (
    PARAM_REQUEST,
    UPDATE,
    preferred_interval,
    preferred_periodicity,
)
from bscontroller.linklayer.features import LeFeatureMask
from bscontroller.linklayer.instant import anchor_offset
from tests.unit.linklayer.llcp.harness import (
    CENTRAL,
    PERIPHERAL,
    PROCEDURE_COLLISION,
    ErrorCode,
    Opcode,
    connection_param_req,
    connection_param_rsp,
    connection_update_ind,
    hci,
    instant_of,
    reject_ext_ind,
    reject_ind,
    unknown_rsp,
)

UPDATE_DONE = hci.HCI_LE_Connection_Update_Complete_Event
REMOTE_REQUEST = hci.HCI_LE_Remote_Connection_Parameter_Request_Event
DISCONNECTED = hci.HCI_Disconnection_Complete_Event
# Either mask hides the remote request from the Host (Vol 4, Part E, 7.3.1, 7.8.1).
REMOTE_REQUEST_MASKS = ['le_meta', 'subevent']


def mask_remote_request(controller, mask: str) -> None:
    if mask == 'le_meta':
        controller.event_mask &= ~(1 << (hci.HCI_LE_META_EVENT - 1))
    else:
        controller.le_event_mask &= ~(
            1 << (hci.HCI_LE_REMOTE_CONNECTION_PARAMETER_REQUEST_EVENT - 1)
        )


def request(iut, minimum, maximum=None, latency=0, timeout=100, *, status=0):
    iut.host_start(
        'request_connection_update',
        minimum,
        minimum if maximum is None else maximum,
        latency,
        timeout,
        status=status,
    )


def unpack_update(payload):
    return UPDATE.unpack(payload[1:])


def unpack_param(payload):
    return PARAM_REQUEST.unpack(payload[1:])


def assert_idle(iut):
    assert (
        not iut.connection.llcp.local_procedure_busy
        and iut.connection.llcp.response_deadline_us is None
    )
    iut.lt_rx_q_is_empty()


def complete_update_at_instant(iut, update, *, notify=True, interval=None):
    iut.wait_instant(instant_of(update))
    iut.event_prepare()
    interval = interval or unpack_update(update)[2]
    assert iut.connection.parameters.interval == interval
    if notify:
        iut.ut_rx(UPDATE_DONE, status=0, connection_interval=interval)
    iut.ut_rx_q_is_empty()
    assert_idle(iut)


def test_peer_parameter_request_holds_slot_through_instant(peripheral):
    """Defer a new local procedure until the peer's timing update applies."""
    peripheral.event_prepare()
    peripheral.lt_tx(connection_param_req(30, 40))
    peripheral.ut_rx(REMOTE_REQUEST)
    assert peripheral.host('reply_parameters', 30, 40, 0, 100) == ErrorCode.SUCCESS
    peripheral.lt_rx(Opcode.LL_CONNECTION_PARAM_RSP)
    peripheral.tx_ack()
    peripheral.host_start('read_remote_version')
    peripheral.event_done()
    peripheral.event_prepare()
    peripheral.lt_rx_q_is_empty()

    peripheral.lt_tx(connection_param_req(32, 40))
    peripheral.lt_rx(
        Opcode.LL_REJECT_EXT_IND,
        reject_ext_ind(Opcode.LL_CONNECTION_PARAM_REQ, PROCEDURE_COLLISION),
    )
    peripheral.tx_ack()
    peripheral.ut_rx_q_is_empty()

    instant = peripheral.event_counter + 6
    peripheral.lt_tx(connection_update_ind(36, instant))
    peripheral.event_done()
    peripheral.wait_instant(instant)
    peripheral.event_prepare()
    peripheral.ut_rx(UPDATE_DONE, status=0, connection_interval=36)
    peripheral.lt_rx(Opcode.LL_VERSION_IND)


# ---------------------------------------------------------------------------
# Central, local
# ---------------------------------------------------------------------------
def test_central_loc_param_req(central):
    """Verify that a Host connection-update request on a Central sends
    LL_CONNECTION_PARAM_REQ, selects an interval from the intersection of the Host and
    peer ranges, and applies it via UPDATE_IND at the Instant (Vol 6, Part B, 5.1.7),
    reporting completion.
    """
    request(central, 30, 40, 1, 200)
    central.event_prepare()
    sent = central.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    assert unpack_param(sent)[:5] == (30, 40, 1, 200, 1)
    assert unpack_param(sent)[5] == central.event_counter
    central.lt_tx(connection_param_rsp(32, 36, latency=1, timeout=200))
    central.event_done()

    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    size, offset, interval, latency, timeout, instant = unpack_update(update)
    # The Central selects from the intersection of Host and peer ranges.
    assert (interval, latency, timeout) == (32, 1, 200)
    assert instant == (central.event_counter + 6) & LL_EVENT_COUNTER_MASK
    central.tx_ack()
    central.event_done()
    complete_update_at_instant(central, update)


def test_central_loc_param_req_disjoint_peer_range(central):
    """A disjoint peer range fails the update with unacceptable parameters."""
    request(central, 30, 40)
    central.event_prepare()
    central.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    central.lt_tx(connection_param_rsp(50, 60))
    central.event_done()
    central.ut_rx(
        UPDATE_DONE, status=ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR
    )
    assert_idle(central)


def test_disconnect_completes_connection_update_waiting_for_subrate(central):
    """Verify a successful Command Status is followed by completion even when the
    connection closes before the update can start (Core Vol 4, Part E, 7.8.18).
    """
    central.set_peer_features(LeFeatureMask.CONNECTION_SUBRATING_HOST_SUPPORT)
    for command in (
        hci.HCI_LE_Subrate_Request_Command(central.handle, 3, 3, 0, 0, 200),
        hci.HCI_LE_Connection_Update_Command(central.handle, 30, 30, 0, 200, 0, 0),
    ):
        central.hci(command)
        central.ut_rx(
            hci.HCI_Command_Status_Event,
            command_opcode=command.op_code,
            status=ErrorCode.SUCCESS,
        )
    central.event_prepare()
    central.lt_rx(Opcode.LL_SUBRATE_IND)

    reason = ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR
    central.connection.complete(reason)
    for event_type in (UPDATE_DONE, hci.HCI_LE_Subrate_Change_Event):
        central.ut_rx(event_type, status=reason, connection_handle=central.handle)
    central.ut_rx(DISCONNECTED, reason=reason)
    assert central.connection.parameters.interval == 24
    central.ut_rx_q_is_empty()


@pytest.mark.parametrize(
    'response',
    [
        unknown_rsp(Opcode.LL_CONNECTION_PARAM_REQ),
        reject_ext_ind(
            Opcode.LL_CONNECTION_PARAM_REQ, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
        ),
    ],
    ids=['unknown', 'reject-unsupported'],
)
@pytest.mark.parametrize('known_features', [False, True])
def test_central_loc_unsupported_falls_back_to_update(
    central, response, known_features
):
    """Verify that when the peer refuses PARAM_REQ as unsupported (via UNKNOWN_RSP or
    REJECT_EXT_IND), the Central falls back to UPDATE_IND with the Host minimum, clears
    only the parameter-request feature bit, and uses UPDATE_IND directly next time (Vol
    6, Part B, 5.1.1), for each refusal kind and for known/unknown peer features.
    """
    features = int(
        LeFeatureMask.CONNECTION_PARAMETERS_REQUEST_PROCEDURE | LeFeatureMask.LE_2M_PHY
    )
    central.set_peer_features(features if known_features else None)
    request(central, 30, 40, 0, 300)
    central.event_prepare()
    central.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    central.lt_tx(response)
    central.event_done()
    central.ut_rx_q_is_empty()
    # The Central falls back to UPDATE_IND with the Host minimum (5.1.1).
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    assert unpack_update(update)[2:5] == (30, 0, 300)
    central.tx_ack()
    central.event_done()
    complete_update_at_instant(central, update)
    # Learned: the peer lacks the procedure; only that bit is cleared.
    assert not central.controls.connection_parameters.supports_parameter_request
    assert central.connection.peer_features == (
        features & ~int(LeFeatureMask.CONNECTION_PARAMETERS_REQUEST_PROCEDURE)
        if known_features
        else None
    )
    # The next Host request goes directly to UPDATE_IND.
    request(central, 24)
    central.event_prepare()
    central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)


def test_central_loc_known_unsupported_peer_uses_update_directly(central):
    """A Central skips PARAM_REQ for a peer known to lack the feature."""
    central.set_peer_features(0)
    request(central, 50, 60, 0, 300)
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    assert unpack_update(update)[2] == 50
    assert central.connection.llcp.response_deadline_us is None
    central.tx_ack()
    central.event_done()
    complete_update_at_instant(central, update)


@pytest.mark.parametrize(
    'response,status',
    [
        (
            reject_ext_ind(
                Opcode.LL_CONNECTION_PARAM_REQ,
                ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR,
            ),
            ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR,
        ),
        (
            reject_ind(ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR),
            ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR,
        ),
        (
            reject_ext_ind(Opcode.LL_CONNECTION_PARAM_REQ, PROCEDURE_COLLISION),
            PROCEDURE_COLLISION,
        ),
    ],
    ids=['reject-ext', 'reject-legacy', 'collision'],
)
@pytest.mark.parametrize('role', [CENTRAL, PERIPHERAL])
def test_loc_param_req_rejected(iut, role, response, status):
    """A rejected PARAM_REQ completes the update with the refusal's status."""
    dut = iut(role)
    request(dut, 30)
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    dut.lt_tx(response)
    dut.event_done()
    dut.ut_rx(UPDATE_DONE, status=status, connection_interval=24)
    dut.ut_rx_q_is_empty()
    assert_idle(dut)
    assert not dut.connection.llcp.local_procedure_busy


def test_loc_rejection_for_other_procedure_is_not_ours(central):
    """A rejection naming a different opcode does not end our update."""
    request(central, 30)
    deadline = central.connection.llcp.response_deadline_us
    central.event_prepare()
    central.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    central.lt_tx(
        reject_ext_ind(
            Opcode.LL_PHY_REQ, ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR
        )
    )
    central.event_done()
    central.ut_rx_q_is_empty()
    assert central.controls.connection_parameters.parameter_request
    assert central.connection.llcp.response_deadline_us == deadline


@pytest.mark.parametrize('role', [CENTRAL, PERIPHERAL])
def test_loc_param_req_response_timeout(iut, role):
    """A PARAM_REQ response timeout disconnects the link."""
    dut = iut(role)
    request(dut, 30)
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    dut.tx_ack()
    dut.event_done()
    assert not dut.expire_response_timer(early_us=1)
    assert dut.elapse(1)
    dut.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)


def test_central_loc_update_has_no_response_timer(central):
    """A Central-only UPDATE_IND path arms no response timer."""
    central.set_peer_features(0)
    request(central, 40)
    central.controller.le_procedures.ll.classify_channels(0x0F)
    assert central.connection.llcp.next_deadline_us is None


@pytest.mark.parametrize(
    'arguments,status',
    [
        ((6, 5, 0, 100), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        ((5, 5, 0, 100), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        ((24, 24, 500, 100), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        ((24, 24, 0, 9), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
    ],
)
def test_host_admission_rejects_invalid_parameters(central, arguments, status):
    """Invalid update parameters are rejected at admission."""
    request(central, *arguments, status=status)
    assert not central.connection.event.queue


def test_host_admission_rejects_invalid_ce_lengths(central):
    """Invalid connection-event-length hints are rejected at admission."""
    status = central.host(
        'request_connection_update', 24, 24, 0, 100, min_ce_length=1, max_ce_length=0
    )
    assert status == ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR


def test_host_admission_busy(central):
    """A second update request while one is outstanding is disallowed."""
    request(central, 30)
    request(central, 40, status=ErrorCode.COMMAND_DISALLOWED_ERROR)
    assert len(central.connection.event.queue) == 1


def test_host_admission_unknown_handle(central):
    """A connection update on an unknown handle is refused."""
    status = central.controller.le_procedures.ll.connections.request_connection_update(
        0x0EFF, 24, 24, 0, 100
    )
    assert status == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR


def test_periph_loc_rejected_for_known_unsupported_peer(peripheral):
    """A Peripheral cannot update a peer known to lack the feature."""
    peripheral.set_peer_features(0)
    request(peripheral, 30, status=ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR)


# ---------------------------------------------------------------------------
# Peripheral, local
# ---------------------------------------------------------------------------
def test_periph_loc(peripheral):
    """Verify that a Host update on a Peripheral sends PARAM_REQ, waits for the
    Central's UPDATE_IND, and completes only once the Instant has passed (Vol 6, Part B,
    5.1.7.2).
    """
    request(peripheral, 30, 40, 0, 200)
    peripheral.event_prepare()
    sent = peripheral.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    assert unpack_param(sent)[:4] == (30, 40, 0, 200)
    peripheral.tx_ack()
    peripheral.event_done()
    instant = peripheral.event_counter + 6
    peripheral.event_prepare()
    peripheral.lt_tx(connection_update_ind(36, instant, timeout=200))
    peripheral.event_done()
    # The procedure completes only once the Instant has passed (5.1.7.2).
    assert peripheral.connection.llcp.response_deadline_us
    peripheral.wait_instant(instant)
    peripheral.event_prepare()
    assert peripheral.connection.parameters.interval == 36
    peripheral.ut_rx(UPDATE_DONE, status=0, connection_interval=36)
    peripheral.ut_rx_q_is_empty()
    assert_idle(peripheral)


def test_periph_loc_central_rejects(peripheral):
    """A Peripheral reports failure when the Central rejects PARAM_REQ."""
    request(peripheral, 30)
    peripheral.event_prepare()
    peripheral.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    peripheral.lt_tx(
        reject_ext_ind(
            Opcode.LL_CONNECTION_PARAM_REQ, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
        )
    )
    peripheral.event_done()
    # A Peripheral cannot fall back; it reports the failure.
    peripheral.ut_rx(UPDATE_DONE, status=ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR)
    peripheral.ut_rx_q_is_empty()
    request(peripheral, 30, status=ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR)


# ---------------------------------------------------------------------------
# Central, remote
# ---------------------------------------------------------------------------
def test_central_rem_host_accepts(central):
    """Verify that a peer-initiated PARAM_REQ is surfaced to the Host, and once the Host
    replies with accepted parameters the Central issues UPDATE_IND and completes at the
    Instant (Vol 6, Part B, 5.1.7).
    """
    central.event_prepare()
    central.lt_tx(connection_param_req(30, 40, latency=1, timeout=200))
    central.event_done()
    central.ut_rx(
        REMOTE_REQUEST, interval_min=30, interval_max=40, max_latency=1, timeout=200
    )
    assert central.connection.llcp.response_deadline_us
    assert central.host('reply_parameters', 34, 40, 1, 200) == ErrorCode.SUCCESS
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    assert unpack_update(update)[2:5] == (34, 1, 200)
    central.tx_ack()
    central.event_done()
    complete_update_at_instant(central, update)


def test_central_rem_host_rejects(central):
    """Verify that when the Host rejects a peer PARAM_REQ, the Central sends
    REJECT_EXT_IND with the Host's reason, and further Host replies for the answered
    request are disallowed.
    """
    central.event_prepare()
    central.lt_tx(connection_param_req(30))
    central.event_done()
    central.ut_rx(REMOTE_REQUEST)
    reason = ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR
    assert central.host('reject_parameters', reason) == ErrorCode.SUCCESS
    central.event_prepare()
    central.lt_rx(
        Opcode.LL_REJECT_EXT_IND,
        reject_ext_ind(Opcode.LL_CONNECTION_PARAM_REQ, reason),
    )
    central.tx_ack()
    central.event_done()
    central.ut_rx_q_is_empty()
    assert_idle(central)
    # Once answered, further Host replies are disallowed.
    assert (
        central.host('reject_parameters', reason) == ErrorCode.COMMAND_DISALLOWED_ERROR
    )
    assert (
        central.host('reply_parameters', 30, 30, 0, 100)
        == ErrorCode.COMMAND_DISALLOWED_ERROR
    )


def test_central_rem_host_reply_is_validated(central):
    """An invalid Host reply to a peer PARAM_REQ is rejected, request kept."""
    central.event_prepare()
    central.lt_tx(connection_param_req(30))
    central.event_done()
    central.ut_rx(REMOTE_REQUEST)
    assert (
        central.host('reply_parameters', 30, 20, 0, 100)
        == ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
    )
    assert central.controls.connection_parameters.remote_parameters is not None


def test_central_rem_host_does_not_answer(central):
    """A Host that never answers a peer PARAM_REQ triggers a timeout."""
    central.event_prepare()
    central.lt_tx(connection_param_req(30))
    central.event_done()
    central.ut_rx(REMOTE_REQUEST)
    assert central.expire_response_timer()
    central.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)


@pytest.mark.parametrize('mask', REMOTE_REQUEST_MASKS)
def test_central_rem_masked_event_rejects_automatically(central, mask):
    """A masked remote-request event makes the Central reject automatically (Core Vol 6,
    Part B, 5.1.7.2).
    """
    mask_remote_request(central.controller, mask)
    central.event_prepare()
    central.lt_tx(connection_param_req(30))
    central.event_done()
    central.ut_rx_q_is_empty()
    central.event_prepare()
    central.lt_rx(
        Opcode.LL_REJECT_EXT_IND,
        reject_ext_ind(
            Opcode.LL_CONNECTION_PARAM_REQ, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
        ),
    )


def test_central_rem_identical_parameters_need_no_host(central):
    """Verify that when the peer requests the parameters already in use, the Central
    issues UPDATE_IND without surfacing the request to the Host and reports no
    completion because nothing changes.
    """
    parameters = central.connection.parameters
    central.event_prepare()
    central.lt_tx(
        connection_param_req(
            parameters.interval, latency=parameters.latency, timeout=parameters.timeout
        )
    )
    central.event_done()
    central.ut_rx_q_is_empty()
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    central.tx_ack()
    central.event_done()
    # Unchanged parameters and no Host involvement: no completion event.
    complete_update_at_instant(central, update, notify=False)


@pytest.mark.parametrize(
    'periodicity,offsets,expected_interval',
    [
        (6, (0xFFFF,) * 6, 36),
        (0, (5, 0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF), 34),
        (0, (40, 3, 0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF), 34),
    ],
    ids=['periodicity', 'first-offset', 'skip-oversized-offset'],
)
def test_central_rem_preferences(central, periodicity, offsets, expected_interval):
    """Verify that the interval chosen for UPDATE_IND respects the peer's preferred
    periodicity and that the window offset follows the first usable anchor offset,
    across periodicity-only, first-offset and oversized-offset cases.
    """
    central.event_prepare()
    central.lt_tx(
        connection_param_req(
            34, 40, periodicity=periodicity, reference=0, offsets=offsets
        )
    )
    central.event_done()
    central.ut_rx(REMOTE_REQUEST)
    central.host('reply_parameters', 34, 40, 0, 100)
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    _, offset, interval, *_ = unpack_update(update)
    assert interval == expected_interval
    usable = [value for value in offsets if value < interval]
    if usable:
        old = central.connection.parameters.interval
        assert offset == anchor_offset(
            (0, usable[0]), instant_of(update), old, interval
        )
    else:
        assert offset == 0


@pytest.mark.parametrize(
    'fields',
    [
        dict(minimum=5),
        dict(minimum=30, maximum=20),
        dict(minimum=30, latency=500),
        dict(minimum=30, timeout=9),
        dict(minimum=3200, timeout=100),
    ],
    ids=['interval-low', 'min-gt-max', 'latency', 'timeout-low', 'timeout-short'],
)
@pytest.mark.parametrize('role', [CENTRAL, PERIPHERAL])
def test_rem_invalid_param_req(iut, role, fields):
    """Verify that a peer PARAM_REQ violating interval, min<=max, latency or timeout
    bounds is answered with REJECT_EXT_IND (invalid parameters) and never reaches the
    Host, for both roles across several invalid field sets.
    """
    dut = iut(role)
    fields = dict(fields)
    minimum = fields.pop('minimum')
    dut.event_prepare()
    dut.lt_tx(connection_param_req(minimum, **fields))
    dut.event_done()
    dut.event_prepare()
    dut.lt_rx(
        Opcode.LL_REJECT_EXT_IND,
        reject_ext_ind(
            Opcode.LL_CONNECTION_PARAM_REQ,
            ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR,
        ),
    )
    dut.ut_rx_q_is_empty()


def test_central_invalid_param_rsp_is_rejected(central):
    """An out-of-range PARAM_RSP is rejected as invalid parameters."""
    request(central, 30)
    central.event_prepare()
    central.lt_rx(Opcode.LL_CONNECTION_PARAM_REQ)
    central.lt_tx(connection_param_rsp(5))
    central.event_done()
    central.event_prepare()
    central.lt_rx(
        Opcode.LL_REJECT_EXT_IND,
        reject_ext_ind(
            Opcode.LL_CONNECTION_PARAM_RSP,
            ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR,
        ),
    )


def test_central_receives_update_ind_answers_unsupported(central):
    """A Central answers a received CONNECTION_UPDATE_IND with UNKNOWN_RSP."""
    central.event_prepare()
    central.lt_tx(connection_update_ind(30, 10))
    central.event_done()
    central.event_prepare()
    central.lt_rx(Opcode.LL_UNKNOWN_RSP, unknown_rsp(Opcode.LL_CONNECTION_UPDATE_IND))


def test_central_unsolicited_param_rsp_is_ignored(central):
    """A Central silently ignores an unsolicited PARAM_RSP."""
    central.event_prepare()
    central.lt_tx(connection_param_rsp(30))
    central.event_done()
    central.run_events(2)
    central.ut_rx_q_is_empty()


# ---------------------------------------------------------------------------
# Peripheral, remote
# ---------------------------------------------------------------------------
def test_periph_rem_param_req(peripheral):
    """Verify that a Peripheral surfaces a peer PARAM_REQ to the Host, answers with
    PARAM_RSP keeping the Central's periodicity preference, and completes when the
    Central's UPDATE_IND applies at the Instant.
    """
    peripheral.event_prepare()
    peripheral.lt_tx(connection_param_req(30, 40, periodicity=10))
    peripheral.event_done()
    peripheral.ut_rx(REMOTE_REQUEST, interval_min=30, interval_max=40)
    peripheral.host('reply_parameters', 30, 40, 0, 100)
    peripheral.event_prepare()
    response = peripheral.lt_rx(Opcode.LL_CONNECTION_PARAM_RSP)
    # The Peripheral keeps the Central's periodicity preference.
    assert unpack_param(response)[:5] == (30, 40, 0, 100, 10)
    peripheral.tx_ack()
    peripheral.event_done()
    assert peripheral.connection.llcp.response_deadline_us
    instant = peripheral.event_counter + 6
    peripheral.event_prepare()
    peripheral.lt_tx(connection_update_ind(40, instant))
    peripheral.event_done()
    assert peripheral.connection.llcp.response_deadline_us
    peripheral.wait_instant(instant)
    peripheral.event_prepare()
    peripheral.ut_rx(UPDATE_DONE, status=0, connection_interval=40)
    assert_idle(peripheral)


def test_periph_rem_param_req_no_update_ind(peripheral):
    """A missing UPDATE_IND after PARAM_RSP times out and disconnects."""
    peripheral.event_prepare()
    peripheral.lt_tx(connection_param_req(30))
    peripheral.event_done()
    peripheral.ut_rx(REMOTE_REQUEST)
    peripheral.host('reply_parameters', 30, 30, 0, 100)
    peripheral.event_prepare()
    peripheral.lt_rx(Opcode.LL_CONNECTION_PARAM_RSP)
    peripheral.tx_ack()
    peripheral.event_done()
    assert peripheral.expire_response_timer()
    peripheral.ut_rx(DISCONNECTED, reason=ErrorCode.LMP_OR_LL_RESPONSE_TIMEOUT_ERROR)


@pytest.mark.parametrize(
    'notify',
    [True, False],
    ids=['changed', 'unchanged'],
)
def test_periph_rem_update_ind(peripheral, notify):
    """Verify that a Peripheral applies a Central UPDATE_IND at its Instant and reports
    completion only when the interval actually changes, for the changed and unchanged
    cases.
    """
    parameters = peripheral.connection.parameters
    interval = 40 if notify else parameters.interval
    instant = peripheral.event_counter + 6
    peripheral.event_prepare()
    peripheral.lt_tx(
        connection_update_ind(
            interval, instant, latency=parameters.latency, timeout=parameters.timeout
        )
    )
    peripheral.event_done()
    peripheral.wait_instant(instant)
    peripheral.event_prepare()
    assert peripheral.connection.parameters.interval == interval
    if notify:
        peripheral.ut_rx(UPDATE_DONE, status=0, connection_interval=interval)
    peripheral.ut_rx_q_is_empty()


def test_periph_rem_update_applies_window_and_restarts_supervision(peripheral):
    """Verify that applying a Central UPDATE_IND with a transmit-window offset moves the
    anchor by the offset, restarts the supervision timer from the new anchor, and opens
    a receive window of the window size.
    """
    peripheral.connection.anchor_us = 40_000
    peripheral.connection.event_counter = 0
    peripheral.event_prepare()
    peripheral.lt_tx(connection_update_ind(40, 1, size=3, offset=2, timeout=200))
    peripheral.connection.event_counter = 1
    peripheral.event_prepare()
    connection = peripheral.connection
    expected = 40_000 + 2 * LL_CONN_INTERVAL_UNIT_US
    assert connection.anchor_us == connection.supervision_restart_us == expected
    assert connection.supervision_deadline_us == (
        expected + 200 * LL_SUPERVISION_TIMEOUT_UNIT_US
    )
    assert connection.update_window
    assert connection.receive_window_us == 3 * LL_CONN_INTERVAL_UNIT_US


def test_periph_rem_update_at_current_instant_has_no_window_offset(peripheral):
    """A peer UPDATE_IND at the current Instant applies with no window shift."""
    old_anchor = peripheral.connection.anchor_us
    peripheral.event_prepare()
    peripheral.lt_tx(
        connection_update_ind(40, peripheral.event_counter, size=1, offset=2)
    )
    assert peripheral.connection.parameters.interval == 40
    assert peripheral.connection.anchor_us == old_anchor
    assert not peripheral.connection.update_window
    peripheral.ut_rx(UPDATE_DONE, status=0)


@pytest.mark.parametrize(
    'kw',
    [
        dict(interval=5),
        dict(interval=30, size=0),
        dict(interval=30, size=30),
        dict(interval=30, offset=31),
        dict(interval=30, latency=500),
        dict(interval=30, timeout=9),
    ],
    ids=['interval', 'window-zero', 'window-ge-interval', 'offset', 'latency', 'to'],
)
def test_periph_rem_invalid_update_closes_link(peripheral, kw):
    """A peer UPDATE_IND with invalid fields closes the link."""
    kw = dict(kw)
    interval = kw.pop('interval')
    peripheral.event_prepare()
    peripheral.lt_tx(connection_update_ind(interval, 10, **kw))
    assert peripheral.connection.closed
    peripheral.ut_rx(DISCONNECTED, reason=ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR)


@pytest.mark.parametrize('distance', [-1, 0x8000])
def test_periph_rem_update_instant_passed(peripheral, distance):
    """A peer UPDATE_IND with a past Instant closes the link."""
    peripheral.connection.event_counter = 10
    peripheral.event_prepare()
    peripheral.lt_tx(connection_update_ind(40, (10 + distance) & 0xFFFF))
    peripheral.ut_rx(DISCONNECTED, reason=ErrorCode.INSTANT_PASSED_ERROR)


def test_periph_rem_second_instant_while_pending_closes_link(peripheral):
    """A second UPDATE_IND while one is pending closes the link."""
    peripheral.event_prepare()
    peripheral.lt_tx(connection_update_ind(40, 20))
    peripheral.event_done()
    peripheral.event_prepare()
    peripheral.lt_tx(connection_update_ind(50, 22))
    peripheral.ut_rx(DISCONNECTED, reason=ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR)


@pytest.mark.parametrize('mask', REMOTE_REQUEST_MASKS)
def test_periph_rem_masked_event_rejects_automatically(peripheral, mask):
    """A masked remote-request event makes the Peripheral reject automatically (Core Vol
    6, Part B, 5.1.7.2).
    """
    mask_remote_request(peripheral.controller, mask)
    peripheral.event_prepare()
    peripheral.lt_tx(connection_param_req(30))
    peripheral.event_done()
    peripheral.event_prepare()
    peripheral.lt_rx(
        Opcode.LL_REJECT_EXT_IND,
        reject_ext_ind(
            Opcode.LL_CONNECTION_PARAM_REQ, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
        ),
    )
    peripheral.ut_rx_q_is_empty()


# ---------------------------------------------------------------------------
# Central local update: Instant and anchor at first transmission
# ---------------------------------------------------------------------------
def test_central_loc_update_instant_assigned_at_first_transmission(central):
    """Verify that when queued ACL data delays the UPDATE_IND, its Instant is computed
    from the event counter at the actual first transmission, and a retransmission keeps
    that value.
    """
    central.set_peer_features(0)
    # Older ACL data delays the control PDU by two connection events.
    central.connection.enqueue_acl(False, b'first')
    central.connection.enqueue_acl(False, b'second')
    request(central, 40)
    for _ in range(2):
        central.event_prepare()
        central.lt_rx_data()
        central.tx_ack()
        central.event_done()
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    assert instant_of(update) == (central.event_counter + 6) & LL_EVENT_COUNTER_MASK
    # A retransmission keeps the already transmitted value.
    central.event_done()
    central.event_prepare()
    assert central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND) == update
    central.tx_ack()


def test_central_rem_offset_is_recomputed_when_indication_is_delayed(central):
    """The window offset is recomputed when the UPDATE_IND is delayed."""
    controls = central.controls
    controls.connection_parameters.request_update(
        18, 0, 300, reference=(central.event_counter, 1)
    )
    payload = central.connection.event.queue[-1].payload
    central.connection.event_counter += 1
    rewritten = controls.prepare(payload)
    _, offset, interval, _, _, instant = UPDATE.unpack(rewritten[1:])
    assert interval == 18
    assert offset == (1 - instant * central.connection.parameters.interval) % interval
    assert controls.pending.parameters.window_offset == offset
    assert controls.pending.instant == instant


def test_central_loc_update_unacked_at_instant_closes_link(central):
    """An unacknowledged UPDATE_IND at its Instant closes the link."""
    central.set_peer_features(0)
    request(central, 40)
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    central.event_done()
    central.connection.event_counter = instant_of(update)
    central.event_prepare()
    central.ut_rx(DISCONNECTED, reason=ErrorCode.INSTANT_PASSED_ERROR)


def test_central_loc_update_not_yet_sent_waits(central):
    """An Instant reached before UPDATE_IND is sent does not close the link."""
    central.set_peer_features(0)
    request(central, 40)
    pending = central.controls.pending
    central.connection.event_counter = pending.instant
    central.event_prepare()
    assert not central.connection.closed and central.controls.pending is pending


def test_central_loc_update_applies_window_offset(central):
    """A Central applies its own UPDATE_IND window offset at the Instant."""
    central.set_peer_features(0)
    central.controls.connection_parameters.request_update(40, 0, 100, reference=(0, 5))
    central.event_prepare()
    update = central.lt_rx(Opcode.LL_CONNECTION_UPDATE_IND)
    central.tx_ack()
    central.event_done()
    _, offset, *_ = unpack_update(update)
    central.wait_instant(instant_of(update))
    anchor = central.connection.anchor_us
    central.event_prepare()
    assert central.connection.anchor_us == anchor + offset * LL_CONN_INTERVAL_UNIT_US
    central.ut_rx(UPDATE_DONE, status=0, connection_interval=40)


# ---------------------------------------------------------------------------
# Pure policy functions
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'minimum,maximum,periodicity,selected',
    [(13, 19, 6, 18), (12, 18, 6, 12), (13, 17, 6, 13), (13, 19, 0, 13)],
)
def test_preferred_interval_respects_accepted_bounds(
    minimum, maximum, periodicity, selected
):
    """preferred_interval picks a value honouring bounds and periodicity."""
    assert preferred_interval(minimum, maximum, periodicity) == selected


@pytest.mark.parametrize(
    'reference,instant,old_interval,interval,expected',
    [
        ((1, 1), 7, 24, 24, 1),
        ((1, 23), 7, 24, 24, 23),
        ((1, 1), 8, 24, 18, 13),
        ((LL_EVENT_COUNTER_MASK - 2, 1), 3, 24, 18, 1),
    ],
)
def test_preferred_anchor_uses_reference_counter_and_wrap(
    reference, instant, old_interval, interval, expected
):
    """anchor_offset computes the window offset with counter wrap."""
    assert anchor_offset(reference, instant, old_interval, interval) == expected


@pytest.mark.parametrize(
    'minimum,maximum,preference,expected',
    [(18, 18, 6, 0), (13, 19, 0, 1), (13, 19, 6, 6), (13, 19, 20, 1)],
)
def test_periodicity_prefers_peer_value_only_for_a_range(
    minimum, maximum, preference, expected
):
    """Verify that the pure preferred_periodicity function honours the peer's
    periodicity preference only when the accepted interval range leaves room, otherwise
    falling back to 1, across several cases.
    """
    assert preferred_periodicity(minimum, maximum, preference) == expected
