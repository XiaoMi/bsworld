# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Connected isochronous group configuration, registry, and active event execution.

See Bluetooth Core Vol 6, Part B, 5.1.15. CIS LLCP setup, collision, and
termination exchanges live in ``CisSetupProcedure``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum, auto
from functools import partial
from typing import TYPE_CHECKING

from bscontroller.errors import ErrorCode
from bscontroller.linklayer import ControlOpcode as Opcode
from bscontroller.linklayer.api import CigConfig, CisEstablished
from bscontroller.linklayer.cis import CisEvent, CisEventParameters
from bscontroller.linklayer.cis_parameters import (
    ISO_INTERVAL_UNIT_US,
    CisIndication,
    CisWindow,
    UnsupportedCisParameters,
    event_distance,
    plan_cig,
    valid_cis_supervision_timeout,
)
from bscontroller.linklayer.cis_setup import CisSetupProcedure
from bscontroller.linklayer.resource import PendingOperation
from bscontroller.linklayer.scheduler import RadioPriority, RadioReservation
from bscontroller.radio.base import wait_until_us

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from bscontroller.linklayer.connection import Connection
    from bscontroller.linklayer.connection_event import Outbound
    from bscontroller.linklayer.iso import IsoDataPaths
    from bscontroller.linklayer.listener import ConnectedIsoListener
    from bscontroller.linklayer.procedure import ProcedureContext
    from bscontroller.radio.base import Radio

SUCCESS = ErrorCode.SUCCESS
UNKNOWN = ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
DISALLOWED = ErrorCode.COMMAND_DISALLOWED_ERROR
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
UNSUPPORTED = ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR
NO_RESOURCES = ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR
CANCELLED = ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR
LOCAL_TERMINATED = ErrorCode.CONNECTION_TERMINATED_BY_LOCAL_HOST_ERROR

MAX_CIS_PER_CIG = 31


class Setup(Enum):
    CONFIGURED = auto()
    QUEUED = auto()
    REQUEST = auto()
    HOST = auto()
    RESPONSE = auto()
    INDICATION = auto()
    ACTIVE = auto()
    TERMINATING = auto()


@dataclass
class Cis:
    handle: int
    cig_id: int
    cis_id: int
    parameters: CisEventParameters
    connection: Connection | None = None
    central: bool = True
    stage: Setup = Setup.CONFIGURED
    window: CisWindow | None = None
    event: CisEvent | None = None
    setup_deadline_us: int | None = None
    procedure: ProcedureContext | None = None
    reported: bool = False
    cancellation: bool = False
    termination: bytes | None = None
    failure: int | None = None
    indication: CisIndication | None = None
    queued_setup: Outbound | None = None
    queued_termination: Outbound | None = None

    @property
    def setup_pending(self) -> bool:
        if self.stage == Setup.ACTIVE:
            # The initiator waits for establishment before starting another LLCP
            # (6.B.5.1.15). A Peripheral that received LL_CIS_IND can already
            # route the next ACL setup exchange to a different CIS.
            return self.central and (
                not self.reported or self.event.awaiting_indication_ack
            )
        return self.stage in (
            Setup.REQUEST,
            Setup.HOST,
            Setup.RESPONSE,
            Setup.INDICATION,
        )


@dataclass
class Cig:
    config: CigConfig
    streams: dict[int, Cis] = field(default_factory=dict)
    started: bool = False

    @property
    def reference_event(self) -> CisEvent | None:
        return next(
            (
                stream.event
                for stream in self.streams.values()
                if stream.event is not None
            ),
            None,
        )

    @property
    def spans_acls(self) -> bool:
        connections = {stream.connection for stream in self.streams.values()}
        connections.discard(None)
        return len(connections) > 1


class CigManager:
    def __init__(
        self,
        radio: Radio,
        listener: ConnectedIsoListener,
        iso: IsoDataPaths,
        *,
        available_handles: Callable[[], Iterator[int]],
        find_connection: Callable[[int], Connection | None],
        host_supports_cis: Callable[[], bool],
        new_access_address: Callable[[], int],
        used_access_addresses: Callable[[], set[int]],
    ):
        self.radio = radio
        self.listener = listener
        self.iso = iso
        self.available_handles = available_handles
        self.find_connection = find_connection
        self.host_supports_cis = host_supports_cis
        self.new_access_address = new_access_address
        self.used_access_addresses = used_access_addresses
        self.groups: dict[int, Cig] = {}
        self.streams: dict[int, Cis] = {}
        self.connection_accept_timeout = 0x1F40
        self.setup = CisSetupProcedure(self)

    # -- Registry & queries -------------------------------------------------

    def connection_handles(self) -> set[int]:
        return set(self.streams)

    def contains(self, handle: int) -> bool:
        return handle in self.streams

    def has_created_cis(self, connection: Connection) -> bool:
        return any(
            stream.connection is connection and stream.event is not None
            for stream in self.streams.values()
        )

    def fits_supervision_timeout(self, connection: Connection, timeout: int) -> bool:
        """Retain the ACL timeout bound once a stream has reserved its timing."""
        return all(
            valid_cis_supervision_timeout(stream.parameters.interval_us, timeout)
            for stream in self.streams.values()
            if stream.connection is connection and stream.window is not None
        )

    def access_addresses(self) -> set[int]:
        return {
            stream.indication.access_address
            for stream in self.streams.values()
            if stream.indication is not None
        }

    def reset(self) -> None:
        self.connection_accept_timeout = 0x1F40
        self.streams.clear()
        self.groups.clear()

    def events(self) -> Iterator[CisEvent]:
        for stream in self.streams.values():
            if stream.event is not None and stream.stage == Setup.ACTIVE:
                yield stream.event

    def event_for_handle(self, handle: int) -> CisEvent | None:
        stream = self.streams.get(handle)
        return stream.event if stream is not None else None

    def shift_anchors(self, connection: Connection, correction_us: int) -> None:
        """Keep a Peripheral's active CISes synchronized with their Central."""
        for event in self.events():
            if event.connection is connection:
                event.anchor_us += correction_us

    def waiting_for_establishment(self, handle: int) -> bool:
        stream = self.streams.get(handle)
        return stream is not None and not stream.reported

    def set_accept_timeout(self, timeout: int) -> int:
        # Core Vol 4, Part E, 6.7: units of 625 microseconds.
        if not 1 <= timeout <= 0xB540:
            return INVALID
        self.connection_accept_timeout = timeout
        return SUCCESS

    def iso_link_quality(self, handle: int) -> tuple[int, tuple[int, ...]]:
        event = self.event_for_handle(handle)
        if event is None or not event.established:
            return UNKNOWN, (0,) * 7
        return SUCCESS, event.link_quality()

    def stream_for_ids(
        self, connection: Connection, cig_id: int, cis_id: int
    ) -> Cis | None:
        return next(
            (
                stream
                for stream in self.streams.values()
                if stream.connection is connection
                and stream.cig_id == cig_id
                and stream.cis_id == cis_id
            ),
            None,
        )

    # -- CIG parameter configuration ----------------------------------------

    def set_cig_parameters(self, config: CigConfig) -> tuple[int, tuple[int, ...]]:
        group = self.groups.get(config.cig_id)
        if group is not None and group.started:
            return DISALLOWED, ()
        selected = tuple(item.cis_id for item in config.cis_parameters)
        if len(set(selected)) != len(selected):
            return INVALID, ()
        if group is not None:
            old = {item.cis_id: item for item in group.config.cis_parameters}
            old.update((item.cis_id, item) for item in config.cis_parameters)
            config = replace(config, cis_parameters=tuple(old.values()))
        if len(config.cis_parameters) > MAX_CIS_PER_CIG:
            return ErrorCode.CONNECTION_LIMIT_EXCEEDED_ERROR, ()
        try:
            parameters = plan_cig(config)
        except UnsupportedCisParameters:
            return UNSUPPORTED, ()
        except ValueError:
            return INVALID, ()
        if group is None:
            group = Cig(config)
        for cis_id, stream in group.streams.items():
            params = parameters[cis_id]
            if any(
                self._configured_path(stream.handle, transmit)
                and not (params.c_to_p if transmit else params.p_to_c).bn
                for transmit in (True, False)
            ):
                return DISALLOWED, ()
        new_ids = parameters.keys() - group.streams.keys()
        free = self.available_handles()
        handles = [next(free, None) for _ in new_ids]
        if None in handles:
            return NO_RESOURCES, ()
        self.groups[config.cig_id] = group
        group.config = config
        handle_iterator = iter(handles)
        for cis_id, event_params in parameters.items():
            if cis_id not in group.streams:
                handle = next(handle_iterator)
                stream = Cis(handle, config.cig_id, cis_id, event_params)
                self.streams[handle] = group.streams[cis_id] = stream
            stream = group.streams[cis_id]
            stream.parameters = event_params
            self.configure_paths(stream)
        return SUCCESS, tuple(group.streams[cis_id].handle for cis_id in selected)

    def remove_cig(self, cig_id: int) -> int:
        group = self.groups.get(cig_id)
        if group is None:
            return UNKNOWN
        if any(item.stage != Setup.CONFIGURED for item in group.streams.values()):
            return DISALLOWED
        for item in group.streams.values():
            if self.iso.contains(item.handle):
                self.iso.release(item.handle)
            del self.streams[item.handle]
        del self.groups[cig_id]
        return SUCCESS

    # -- CIS LLCP setup & termination delegation ----------------------------

    def create_cis(self, pairs: tuple[tuple[int, int], ...]) -> int:
        return self.setup.create_cis(pairs)

    def accept_cis(self, handle: int) -> int:
        return self.setup.accept_cis(handle)

    def reject_cis(self, handle: int, reason: int) -> int:
        return self.setup.reject_cis(handle, reason)

    def disconnect(self, handle: int, reason: int) -> int:
        return self.setup.disconnect(handle, reason)

    def busy(self, connection: Connection) -> bool:
        return self.setup.busy(connection)

    def control(self, connection: Connection, payload: bytes) -> bool:
        return self.setup.control(connection, payload)

    def close_acl(self, connection: Connection, reason: int) -> None:
        for stream in tuple(self.streams.values()):
            if stream.connection is connection:
                self.finish(stream, reason)

    # -- Stream activation, teardown & radio scheduling ---------------------

    def activate(self, stream: Cis) -> None:
        connection, indication = stream.connection, stream.indication
        anchor, phase = connection.project_anchor(
            event_distance(connection, indication.conn_event_count)
        )
        anchor += indication.offset_us
        parameters = replace(
            stream.parameters,
            cis_sync_delay_us=indication.cis_sync_delay_us,
            cig_sync_delay_us=indication.cig_sync_delay_us,
        )
        if stream.central and (reference := self.groups[stream.cig_id].reference_event):
            _, phase = reference.anchor_at_or_after(
                anchor
                - (
                    reference.parameters.cis_sync_delay_us
                    - parameters.cis_sync_delay_us
                )
            )
        stream.parameters = parameters
        self.configure_paths(stream)
        stream.event = CisEvent(
            connection,
            stream.handle,
            indication.access_address,
            connection.parameters.crc_init,
            anchor,
            parameters,
            iso=self.iso,
            clock_remainder=phase,
        )
        stream.stage = Setup.ACTIVE
        stream.setup_deadline_us = None
        stream.procedure.stop_response_timer()
        if not stream.central:
            stream.procedure.finish()

    def _snapshot(self, stream: Cis) -> CisEstablished:
        params, tx, rx = (
            stream.parameters,
            stream.parameters.c_to_p,
            stream.parameters.p_to_c,
        )
        return CisEstablished(
            connection_handle=stream.handle,
            cig_sync_delay=params.cig_sync_delay_us,
            cis_sync_delay=params.cis_sync_delay_us,
            transport_latency_c_to_p=params.transport_latency_us(
                central_to_peripheral=True
            ),
            transport_latency_p_to_c=params.transport_latency_us(
                central_to_peripheral=False
            ),
            phy_c_to_p=int(tx.phy),
            phy_p_to_c=int(rx.phy),
            nse=params.nse,
            bn_c_to_p=tx.bn,
            bn_p_to_c=rx.bn,
            ft_c_to_p=tx.ft,
            ft_p_to_c=rx.ft,
            max_pdu_c_to_p=tx.max_pdu,
            max_pdu_p_to_c=rx.max_pdu,
            iso_interval=params.interval_us // ISO_INTERVAL_UNIT_US,
            sub_interval=params.subinterval_us,
            max_sdu_c_to_p=tx.max_sdu,
            max_sdu_p_to_c=rx.max_sdu,
            sdu_interval_c_to_p=tx.sdu_interval_us,
            sdu_interval_p_to_c=rx.sdu_interval_us,
            framing=int(params.framed),
        )

    def _configured_path(self, handle: int, transmit: bool) -> bool:
        path = self.iso.streams.get(handle, {}).get(transmit)
        return path is not None and path.configured

    def configure_paths(self, stream: Cis) -> None:
        """Refresh ISOAL timing while preserving the Central's configured HCI paths."""
        params = stream.parameters
        for forward, direction in ((True, params.c_to_p), (False, params.p_to_c)):
            self.iso.configure_direction(
                stream.handle,
                transmit=stream.central == forward,
                parameters=direction.isoal(
                    framed=params.framed, interval_us=params.interval_us
                )
                if direction.bn
                else None,
                synchronization_delay_us=params.synchronization_delay_us(
                    central_to_peripheral=forward
                ),
            )

    def release(self, stream: Cis) -> None:
        if stream.queued_termination is not None:
            stream.connection.llcp.cancel_queued(stream.queued_termination)
            stream.queued_termination = None
        stream.termination = None
        if stream.procedure is not None:
            stream.procedure.finish()
            stream.procedure = None
        if not stream.central:
            if self.iso.contains(stream.handle):
                self.iso.release(stream.handle)
            del self.streams[stream.handle]
            return
        self.configure_paths(stream)
        stream.stage = Setup.CONFIGURED
        stream.queued_setup = None
        stream.connection = stream.event = stream.window = stream.indication = None
        stream.reported = False
        stream.cancellation = False
        stream.setup_deadline_us = None
        stream.failure = None

    def finish(self, stream: Cis, reason: int) -> None:
        if self.streams.get(stream.handle) is not stream or stream.connection is None:
            return
        if stream.cancellation:
            self.cancelled(stream)
            return
        handle, reported = stream.handle, stream.reported
        self.release(stream)
        if reported:
            self.listener.on_cis_disconnected(handle, reason)
        else:
            self.listener.on_cis_established(CisEstablished(handle), reason)

    def cancelled(self, stream: Cis) -> None:
        self.release(stream)
        self.listener.on_cis_established(CisEstablished(stream.handle), CANCELLED)
        self.listener.on_cis_disconnected(stream.handle, LOCAL_TERMINATED)

    def _expire(self, stream: Cis) -> None:
        if stream.stage == Setup.HOST:
            stream.connection.controls.reject(
                Opcode.LL_CIS_REQ, ErrorCode.CONNECTION_ACCEPT_TIMEOUT_ERROR
            )
            self.finish(stream, ErrorCode.CONNECTION_ACCEPT_TIMEOUT_ERROR)
        elif stream.stage == Setup.INDICATION:
            stream.connection.complete(ErrorCode.INSTANT_PASSED_ERROR)
        elif stream.event is not None:
            self.finish(
                stream,
                ErrorCode.CONNECTION_TIMEOUT_ERROR
                if stream.reported
                else ErrorCode.CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR,
            )

    def _active_stream(self, event: CisEvent) -> Cis | None:
        stream = self.streams.get(event.handle)
        if (
            stream is not None
            and stream.event is event
            and stream.stage == Setup.ACTIVE
            and not event.connection.closed
        ):
            return stream
        return None

    def current(self, event: CisEvent) -> bool:
        """Whether ``event`` still runs an active CIS on an open ACL.

        A Host command can release the CIS during a PHY wait, even if a new CIS
        already has the same numeric handle when the wait ends: each CIS gets
        its own event, so the new one never makes the old event current.
        """
        return self._active_stream(event) is not None

    async def run(self, event: CisEvent) -> None:
        stream = self._active_stream(event)
        if stream is None:
            return
        wanted = partial(self.current, event)
        await event.advance(
            wanted=wanted,
            on_established=None
            if stream.reported
            else partial(self._report_established, event),
        )
        if event.mic_failed and wanted():
            self.finish(
                stream, ErrorCode.CONNECTION_TERMINATED_DUE_TO_MIC_FAILURE_ERROR
            )

    def _report_established(self, event: CisEvent) -> None:
        if (stream := self._active_stream(event)) is not None:
            # Establishment can complete while a local termination is waiting its turn.
            stream.cancellation = False
            stream.reported = True
            if stream.procedure is not None and not event.awaiting_indication_ack:
                stream.procedure.finish()
            self.listener.on_cis_established(self._snapshot(stream), SUCCESS)

    def update(self) -> None:
        """End failed, cancelled, exhausted and expired streams; skip the missed
        events of the others.
        """
        for stream in tuple(self.streams.values()):
            if (
                stream.connection is None
                or self.streams.get(stream.handle) is not stream
            ):
                continue
            if stream.failure is not None:
                self.finish(stream, stream.failure)
                continue
            if stream.cancellation and self.setup.cancel_before_send(stream):
                self.cancelled(stream)
                continue
            event = stream.event if stream.stage == Setup.ACTIVE else None
            if event is not None and event.exhausted:
                self.finish(stream, ErrorCode.CONNECTION_TERMINATED_BY_LOCAL_HOST_ERROR)
                continue
            deadline = (
                event.deadline_us if event is not None else stream.setup_deadline_us
            )
            if deadline is not None and deadline <= self.radio.now_us:
                self._expire(stream)
                continue
            if event is not None:
                event.skip_missed()

    def prepare(self) -> list[PendingOperation]:
        operations = []
        for stream in self.streams.values():
            if stream.connection is None:
                continue
            event = stream.event if stream.stage == Setup.ACTIVE else None
            deadline = (
                event.deadline_us if event is not None else stream.setup_deadline_us
            )
            if deadline is not None:
                if deadline <= self.radio.now_us:
                    # update() has ended it, or it waits for its stage to change.
                    continue
                operations.append(
                    PendingOperation(
                        deadline,
                        RadioPriority.EXPIRY,
                        stream,
                        partial(wait_until_us, self.radio, deadline),
                    )
                )
            if event is not None:
                operations.append(
                    PendingOperation(
                        event.reservation().start_us,
                        RadioPriority.ISOCHRONOUS,
                        event,
                        partial(self.run, event),
                    )
                )
        return operations

    def reservations(self, exclude: object = None) -> list[RadioReservation]:
        return [
            reservation
            for event in self.events()
            if event is not exclude
            for reservation in event.reservations()
        ]
