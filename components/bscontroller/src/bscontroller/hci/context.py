# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared HCI runtime context and base for composed LE command groups."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bscontroller import hci
from bscontroller.hci.acl_events import AclEventReporter
from bscontroller.hci.event_emitter import EventEmitter
from bscontroller.hci.iso_events import IsoEventReporter
from bscontroller.hci.scan_events import ScanEventReporter

if TYPE_CHECKING:
    from bscontroller.hci.controller import Controller
    from bscontroller.linklayer.service import LinkLayerService


SUCCESS = hci.HCI_ErrorCode.SUCCESS
INVALID = hci.HCI_ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
DISALLOWED = hci.HCI_ErrorCode.COMMAND_DISALLOWED_ERROR
UNSUPPORTED = hci.HCI_ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR
UNKNOWN_ADV = hci.HCI_ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR


class LeControllerContext:
    """Shared Controller, Link Layer, and event-reporter collaborators."""

    ll: LinkLayerService

    def __init__(self, controller: Controller):
        self.controller = controller
        self.event_emitter = EventEmitter(controller)
        self.acl_events = AclEventReporter(
            controller, self.event_emitter, lambda: self.ll
        )
        self.scan_events = ScanEventReporter(
            controller, self.event_emitter, self.acl_events, lambda: self.ll
        )
        self.iso_events = IsoEventReporter(
            controller, self.event_emitter, lambda: self.ll
        )

    def address(self, own_address_type: int):
        return (
            self.controller.random_address
            if hci.OwnAddressType(own_address_type).uses_random_fallback
            else self.controller.public_address
        )


class CommandHandlerGroup:
    """Base for one composed group of LE HCI command handlers."""

    def __init__(self, context: LeControllerContext):
        self._context = context

    @property
    def controller(self) -> Controller:
        return self._context.controller

    @property
    def ll(self) -> LinkLayerService:
        return self._context.ll

    @property
    def acl_events(self) -> AclEventReporter:
        return self._context.acl_events

    @property
    def scan_events(self) -> ScanEventReporter:
        return self._context.scan_events

    @property
    def iso_events(self) -> IsoEventReporter:
        return self._context.iso_events

    @property
    def now_us(self) -> int:
        return self._context.ll.now_us

    @property
    def scan_parameters(self):
        return self._context.ll.discovery.scan_parameters

    @property
    def host_channel_map(self):
        return self._context.ll.host_channel_map

    def _address(self, own_address_type: int):
        return self._context.address(own_address_type)

    def _emit_hci_packet(self, packet: hci.HCI_Event | None) -> bool:
        return self._context.event_emitter.emit(packet)

    def _connection_complete_event(self, **parameters):
        return self._context.acl_events.connection_complete_event(**parameters)
