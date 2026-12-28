# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared Connected Isochronous Group and Stream state models."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bscontroller.linklayer.api import CigConfig
    from bscontroller.linklayer.cis import CisEvent, CisEventParameters
    from bscontroller.linklayer.cis_parameters import CisIndication, CisWindow
    from bscontroller.linklayer.connection import Connection
    from bscontroller.linklayer.connection_event import Outbound
    from bscontroller.linklayer.procedure import ProcedureContext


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
