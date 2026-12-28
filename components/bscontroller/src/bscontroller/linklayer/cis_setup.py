# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""CIS LLCP establishment, collision, and termination procedures (Core 6.B.5.1.15)."""

from __future__ import annotations

import struct
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from bscontroller.errors import ErrorCode
from bscontroller.linklayer import ControlOpcode as Opcode
from bscontroller.linklayer.bitstream import valid_access_address
from bscontroller.linklayer.cig_schedule import (
    future_window,
    new_cis_window,
    plan_frame_spaces,
    validate_supervision,
)
from bscontroller.linklayer.cis_parameters import (
    CIS_IND_FIELDS,
    CIS_REQ_FIELDS,
    CIS_WINDOW_FIELDS,
    CisIndication,
    CisRequest,
    CisWindow,
    UnsupportedCisBurstOrFlush,
    UnsupportedCisParameters,
    event_anchor,
)
from bscontroller.linklayer.features import LeFeatureMask
from bscontroller.linklayer.frame_space import REQUEST as FRAME_SPACE_REQUEST
from bscontroller.linklayer.procedure import (
    DIFFERENT_TRANSACTION_COLLISION,
    PROCEDURE_COLLISION,
    DeferredProcedure,
    ProcedureContext,
    ProcedureOrigin,
)
from bscontroller.linklayer.state import Role

if TYPE_CHECKING:
    from bscontroller.linklayer.cig import CigManager, Cis
    from bscontroller.linklayer.connection import Connection

SUCCESS = ErrorCode.SUCCESS
UNKNOWN = ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
DISALLOWED = ErrorCode.COMMAND_DISALLOWED_ERROR
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
REMOTE_UNSUPPORTED = ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
CANCELLED = ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR
LOCAL_TERMINATED = ErrorCode.CONNECTION_TERMINATED_BY_LOCAL_HOST_ERROR

CIS_SETUP_OPCODES = frozenset((Opcode.LL_CIS_REQ, Opcode.LL_CIS_RSP, Opcode.LL_CIS_IND))


class CisSetupProcedure:
    """Own CIS LLCP creation, host accept/reject, indication, and termination flows."""

    def __init__(self, manager: CigManager):
        self._manager = manager

    def create_cis(self, pairs: tuple[tuple[int, int], ...]) -> int:
        from bscontroller.linklayer.cig import Setup

        manager = self._manager
        if not manager.host_supports_cis():
            return DISALLOWED
        if any(
            item.central and not item.reported and item.stage != Setup.CONFIGURED
            for item in manager.streams.values()
        ):
            return DISALLOWED
        if not 1 <= len(pairs) <= 31 or len({handle for handle, _ in pairs}) != len(
            pairs
        ):
            return INVALID
        assignments = []
        for handle, acl_handle in pairs:
            stream = manager.streams.get(handle)
            connection = manager.find_connection(acl_handle)
            if stream is None or not stream.central or connection is None:
                return UNKNOWN
            if stream.stage != Setup.CONFIGURED:
                return ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR
            if connection.role != Role.CENTRAL:
                return DISALLOWED
            assignments.append((stream, connection))
        for stream, connection in assignments:
            stream.connection = connection
            stream.stage = Setup.QUEUED
            manager.groups[stream.cig_id].started = True
            procedure = ProcedureContext(
                Opcode.LL_CIS_REQ,
                frozenset((Opcode.LL_CIS_RSP,)),
                partial(self._receive_setup, stream),
                on_sent=partial(self._setup_sent, stream),
                on_acknowledged=partial(self._setup_acknowledged, stream),
            )
            stream.procedure = procedure
            self._schedule_creation(stream, procedure)
        return SUCCESS

    def accept_cis(self, handle: int) -> int:
        from bscontroller.linklayer.cig import Setup

        manager = self._manager
        stream = manager.streams.get(handle)
        if stream is None:
            return UNKNOWN
        if stream.stage != Setup.HOST:
            return DISALLOWED
        manager.configure_paths(stream)
        self._respond(stream)
        return SUCCESS

    def reject_cis(self, handle: int, reason: int) -> int:
        from bscontroller.linklayer.cig import Setup

        manager = self._manager
        stream = manager.streams.get(handle)
        if stream is None:
            return UNKNOWN
        if stream.stage != Setup.HOST:
            return DISALLOWED
        stream.connection.controls.reject(Opcode.LL_CIS_REQ, reason)
        manager.release(stream)
        return SUCCESS

    def disconnect(self, handle: int, reason: int) -> int:
        from bscontroller.linklayer.cig import Setup

        stream = self._manager.streams.get(handle)
        if stream is None:
            return UNKNOWN
        if (
            stream.stage in (Setup.CONFIGURED, Setup.TERMINATING)
            or (not stream.central and not stream.reported)
            or stream.cancellation
            or stream.termination is not None
        ):
            return DISALLOWED
        connection = stream.connection
        if not stream.reported:
            stream.cancellation = True
        if stream.stage == Setup.ACTIVE or (
            stream.stage == Setup.INDICATION
            and not connection.llcp.cancel_queued(stream.queued_setup)
        ):
            payload = bytes(
                [Opcode.LL_CIS_TERMINATE_IND, stream.cig_id, stream.cis_id, reason]
            )
            stream.termination = payload
            connection.llcp.initiate(
                DeferredProcedure(
                    'cis_termination', partial(self._queue_termination, stream, payload)
                )
            )
        elif stream.stage == Setup.INDICATION:
            connection.controls.reject(Opcode.LL_CIS_RSP, CANCELLED)
            stream.stage = Setup.QUEUED
        return SUCCESS

    def _queue_termination(self, stream: Cis, payload: bytes) -> None:
        from bscontroller.linklayer.cig import Setup

        # A deferred request must still own this incarnation of the CIS.
        if stream.termination is not payload or stream.stage != Setup.ACTIVE:
            return
        connection = stream.connection
        assert connection is not None
        if connection.termination_deadline_us is not None:
            return
        # Stop CIS radio activity when the indication enters the ACL queue (6.B.5.1.16).
        stream.procedure = ProcedureContext(
            Opcode.LL_CIS_TERMINATE_IND,
            frozenset(),
            None,
            on_acknowledged=lambda _: self._manager.finish(stream, LOCAL_TERMINATED),
        )
        stream.queued_termination = connection.llcp.send(
            stream.procedure, payload, priority=True
        )
        stream.stage = Setup.TERMINATING
        stream.setup_deadline_us = None

    def _exchange(self, connection: Connection) -> Cis | None:
        return next(
            (
                stream
                for stream in self._manager.streams.values()
                if stream.connection is connection and stream.setup_pending
            ),
            None,
        )

    def busy(self, connection: Connection) -> bool:
        from bscontroller.linklayer.cig import Setup

        return any(
            stream.connection is connection
            and (stream.setup_pending or stream.stage == Setup.TERMINATING)
            for stream in self._manager.streams.values()
        )

    def _schedule_creation(self, stream: Cis, procedure: ProcedureContext) -> None:
        from bscontroller.linklayer.cig import Setup

        manager = self._manager
        connection = stream.connection

        def ready() -> bool:
            # Finalize the anchor before another stream negotiates a radio gap.
            return not procedure.active or not any(
                item.central and item.stage in (Setup.REQUEST, Setup.INDICATION)
                for item in manager.streams.values()
            )

        def start() -> None:
            if (
                not procedure.active
                or stream.stage != Setup.QUEUED
                or stream.cancellation
            ):
                return
            if connection.peer_features is None:
                connection.controls.features.discover(discovered)
                return
            if (
                not connection.peer_features
                & LeFeatureMask.CONNECTED_ISOCHRONOUS_STREAM_PERIPHERAL
            ):
                manager.finish(stream, REMOTE_UNSUPPORTED)
                return
            try:
                group = manager.groups[stream.cig_id]
                plan_frame_spaces(group, stream)
                stream.window = new_cis_window(group, stream, manager.reservations)
            except ValueError:
                manager.finish(
                    stream, ErrorCode.UNACCEPTABLE_CONNECTION_PARAMETERS_ERROR
                )
                return
            stream.stage = Setup.REQUEST
            stream.queued_setup = connection.llcp.send(
                procedure,
                CisRequest(
                    stream.cig_id, stream.cis_id, stream.parameters, stream.window
                ).encode(),
            )

        def discovered(status: int) -> None:
            if procedure.active:
                if status:
                    manager.finish(stream, status)
                else:
                    self._schedule_creation(stream, procedure)

        # Use the event's applied Instants and current schedule to pick the window.
        connection.llcp.queue_for_event(
            DeferredProcedure('cis_creation', start, ready=ready)
        )

    def _respond(self, stream: Cis) -> None:
        from bscontroller.linklayer.cig import Setup

        connection = stream.connection
        try:
            stream.window = future_window(stream, stream.window)
        except ValueError:
            connection.controls.reject(
                Opcode.LL_CIS_REQ, ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR
            )
            stream.failure = ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR
            return
        stream.stage = Setup.RESPONSE
        stream.setup_deadline_us = None
        connection.llcp.send(
            stream.procedure, bytes([Opcode.LL_CIS_RSP]) + stream.window.encode()
        )

    def _request(self, connection: Connection, payload: bytes) -> None:
        from bscontroller.linklayer.cig import Cis, Setup

        manager = self._manager
        if not manager.host_supports_cis():
            connection.controls.reject(Opcode.LL_CIS_REQ, REMOTE_UNSUPPORTED)
            return
        try:
            request = CisRequest.decode(payload)
            request.window.validate(connection)
            params = request.parameters
            validate_supervision(connection, params.interval_us)
            ifs, mss = connection.controls.frame_space.cis_spaces(
                params.c_to_p.phy, params.p_to_c.phy
            )
            params = replace(params, spacing_us=ifs, minimum_subevent_space_us=mss)
        except UnsupportedCisBurstOrFlush:
            connection.controls.reject(
                Opcode.LL_CIS_REQ, ErrorCode.PARAMETER_OUT_OF_MANDATORY_RANGE_ERROR
            )
            return
        except UnsupportedCisParameters:
            connection.controls.reject(
                Opcode.LL_CIS_REQ, ErrorCode.UNSUPPORTED_LMP_OR_LL_PARAMETER_VALUE_ERROR
            )
            return
        except (ValueError, struct.error):
            connection.controls.reject(
                Opcode.LL_CIS_REQ, ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR
            )
            return
        if self.busy(connection):
            connection.controls.reject(Opcode.LL_CIS_REQ, PROCEDURE_COLLISION)
            return
        if (
            manager.stream_for_ids(connection, request.cig_id, request.cis_id)
            is not None
        ):
            connection.controls.reject(
                Opcode.LL_CIS_REQ, ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR
            )
            return
        handle = next(manager.available_handles(), None)
        if handle is None:
            connection.controls.reject(
                Opcode.LL_CIS_REQ, ErrorCode.CONNECTION_LIMIT_EXCEEDED_ERROR
            )
            return
        stream = Cis(
            handle,
            request.cig_id,
            request.cis_id,
            params,
            connection,
            False,
            Setup.HOST,
            request.window,
            setup_deadline_us=(
                manager.radio.now_us + 625 * manager.connection_accept_timeout
            ),
            procedure=ProcedureContext(
                Opcode.LL_CIS_REQ,
                frozenset((Opcode.LL_CIS_IND,)),
                None,
                origin=ProcedureOrigin.REMOTE,
                blocks_local=True,
            ),
        )
        connection.llcp.start_response_timer(stream.procedure)
        manager.streams[handle] = stream
        frame_space = connection.controls.frame_space
        if frame_space.pending and frame_space.context.transmitted:
            frame_space.collision = True
        if not manager.listener.on_cis_request(
            connection.handle, handle, request.cig_id, request.cis_id
        ):
            self.reject_cis(
                handle, ErrorCode.CONNECTION_REJECTED_DUE_TO_LIMITED_RESOURCES_ERROR
            )

    def _response(self, stream: Cis, payload: bytes) -> None:
        from bscontroller.linklayer.cig import Setup

        manager = self._manager
        connection, params = stream.connection, stream.parameters
        if stream.cancellation:
            connection.controls.reject(Opcode.LL_CIS_RSP, CANCELLED)
            manager.cancelled(stream)
            return
        try:
            window = CisWindow.decode(payload[1:])
            window.validate(connection)
            requested = stream.window.offset_at(
                connection, window.conn_event_count, params.interval_us
            )
            shift = (window.offset_min_us - requested) % params.interval_us
            if shift + window.width_us > stream.window.width_us:
                raise ValueError('CIS response window lies outside request')
            window = future_window(stream, window)
        except ValueError:
            connection.controls.reject(
                Opcode.LL_CIS_RSP, ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR
            )
            manager.finish(stream, ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR)
            return
        # Center a shared CIG in the negotiated gap to leave room for the
        # independent ACL exchanges on both sides of its recurring slot.
        group = manager.groups[stream.cig_id]
        offset = window.offset_min_us
        if group.spans_acls:
            offset += window.width_us // 2
        stream.indication = CisIndication(
            manager.new_access_address(),
            offset,
            params.cig_sync_delay_us,
            params.cis_sync_delay_us,
            window.conn_event_count,
        )
        stream.stage = Setup.INDICATION
        stream.setup_deadline_us = event_anchor(connection, window.conn_event_count)
        stream.queued_setup = connection.llcp.send(
            stream.procedure, stream.indication.encode()
        )

    def _receive_indication(self, stream: Cis, payload: bytes) -> None:
        manager = self._manager
        connection = stream.connection
        indication = CisIndication.decode(payload)
        try:
            anchor = (
                event_anchor(connection, indication.conn_event_count)
                + indication.offset_us
            )
            requested = stream.window.offset_at(
                connection, indication.conn_event_count, stream.parameters.interval_us
            )
            offset = (indication.offset_us - requested) % stream.parameters.interval_us
            if (
                not valid_access_address(indication.access_address)
                or indication.access_address in manager.used_access_addresses()
                or offset > stream.window.width_us
                or anchor < manager.radio.now_us
                or not 0
                < indication.cis_sync_delay_us
                <= indication.cig_sync_delay_us
                < stream.parameters.interval_us
            ):
                raise ValueError('invalid CIS indication')
            stream.indication = indication
        except ValueError:
            manager.finish(stream, ErrorCode.INVALID_LMP_OR_LL_PARAMETERS_ERROR)
            return
        manager.activate(stream)

    def control(self, connection: Connection, payload: bytes) -> bool:
        from bscontroller.linklayer.cig import Setup

        manager = self._manager
        opcode = payload[0]
        if (
            opcode == Opcode.LL_FRAME_SPACE_REQ
            and len(payload) == 1 + FRAME_SPACE_REQUEST.size
            and connection.role == Role.CENTRAL
            and self._frame_space_collides(connection)
        ):
            return True
        if (
            opcode == Opcode.LL_CIS_REQ
            and len(payload) == 1 + CIS_REQ_FIELDS.size + CIS_WINDOW_FIELDS.size
        ):
            self._request(connection, payload)
            return True
        if opcode == Opcode.LL_CIS_TERMINATE_IND and len(payload) == 4:
            stream = manager.stream_for_ids(connection, payload[1], payload[2])
            if stream is not None and stream.stage in (
                Setup.INDICATION,
                Setup.ACTIVE,
                Setup.TERMINATING,
            ):
                # Stop CIS radio activity on receipt, then notify the Host
                # when the ACL acknowledges it (Core Vol 6, Part B, 5.1.16).
                stream.stage = Setup.TERMINATING
                stream.setup_deadline_us = None
                if stream.procedure is not None:
                    stream.procedure.finish()
                stream.procedure = ProcedureContext(
                    Opcode.LL_CIS_TERMINATE_IND,
                    frozenset(),
                    None,
                    origin=ProcedureOrigin.REMOTE,
                    blocks_local=True,
                )
                connection.llcp.start_response_timer(stream.procedure)
                connection.event.after_acknowledgment(
                    partial(
                        self._remote_termination_acknowledged,
                        stream,
                        stream.procedure,
                        payload[3],
                    )
                )
            return True
        stream = self._exchange(connection)
        if stream is None or opcode == Opcode.LL_CIS_RSP:
            return False
        return self._receive_setup(stream, payload)

    def _receive_setup(self, stream: Cis, payload: bytes) -> bool:
        from bscontroller.linklayer.cig import Setup

        opcode = payload[0]
        if (
            opcode == Opcode.LL_CIS_RSP
            and stream.stage == Setup.REQUEST
            and len(payload) == 1 + CIS_WINDOW_FIELDS.size
        ):
            self._response(stream, payload)
            return True
        if (
            opcode == Opcode.LL_CIS_IND
            and stream.stage == Setup.RESPONSE
            and len(payload) == 1 + CIS_IND_FIELDS.size
        ):
            self._receive_indication(stream, payload)
            return True
        if (
            opcode == Opcode.LL_REJECT_EXT_IND
            and len(payload) == 3
            and payload[1] in CIS_SETUP_OPCODES
        ):
            self._manager.finish(stream, payload[2])
            return True
        if (
            opcode == Opcode.LL_UNKNOWN_RSP
            and len(payload) == 2
            and payload[1] in CIS_SETUP_OPCODES
        ):
            self._manager.finish(stream, REMOTE_UNSUPPORTED)
            return True
        return False

    def _frame_space_collides(self, connection: Connection) -> bool:
        """Central wins a collision with a Peripheral Frame Space Update (5.3)."""
        from bscontroller.linklayer.cig import Setup

        for stream in self._manager.streams.values():
            if stream.connection is not connection or stream.reported:
                continue
            if stream.stage == Setup.REQUEST and stream.procedure.transmitted:
                connection.controls.reject(
                    Opcode.LL_FRAME_SPACE_REQ,
                    DIFFERENT_TRANSACTION_COLLISION,
                    priority=True,
                )
                return True
            if stream.stage in (Setup.INDICATION, Setup.ACTIVE):
                connection.complete(DIFFERENT_TRANSACTION_COLLISION)
                return True
        return False

    def _setup_sent(self, stream: Cis, payload: bytes) -> None:
        from bscontroller.linklayer.cig import Setup

        if payload[0] == Opcode.LL_CIS_IND and stream.stage == Setup.INDICATION:
            # The Central creates the CIS on transmission (Core 6.B.5.1.15).
            self._manager.activate(stream)

    def _setup_acknowledged(self, stream: Cis, payload: bytes) -> None:
        from bscontroller.linklayer.cig import Setup

        if payload[0] == Opcode.LL_CIS_IND and stream.stage == Setup.ACTIVE:
            stream.event.start_supervision()
            if stream.reported:
                stream.procedure.finish()

    def _remote_termination_acknowledged(
        self, stream: Cis, procedure: ProcedureContext, reason: int
    ) -> None:
        if stream.procedure is procedure:
            self._manager.finish(stream, reason)

    @staticmethod
    def cancel_before_send(stream: Cis) -> bool:
        from bscontroller.linklayer.cig import Setup

        if stream.stage == Setup.QUEUED:
            return True
        if stream.stage != Setup.REQUEST:
            return False
        return stream.connection.llcp.cancel_queued(stream.queued_setup)
