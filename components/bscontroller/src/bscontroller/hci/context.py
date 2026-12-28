# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""One HCI configuration and notification context shared by LE command groups."""

from typing import TYPE_CHECKING

from bscontroller import hci
from bscontroller.hci.acl_events import AclEventReporter
from bscontroller.hci.event_emitter import EventEmitter
from bscontroller.hci.events import LeControllerEvents
from bscontroller.hci.iso_events import IsoEventReporter
from bscontroller.hci.scan_events import ScanEventReporter

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey

    from bscontroller.hci.controller import Controller
    from bscontroller.linklayer.api import AdvertisingPayload


SUCCESS = hci.HCI_ErrorCode.SUCCESS
INVALID = hci.HCI_ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
DISALLOWED = hci.HCI_ErrorCode.COMMAND_DISALLOWED_ERROR
UNSUPPORTED = hci.HCI_ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR
UNKNOWN_ADV = hci.HCI_ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR


class LeControllerContext(LeControllerEvents):
    """The public Controller owns HCI configuration; RadioLink owns active RF."""

    def __init__(self, controller: 'Controller'):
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
        self.fragments: dict[tuple[int, AdvertisingPayload], bytes] = {}
        self.extended_commands: bool | None = None
        self._p256_private_key: EllipticCurvePrivateKey | None = None

    @property
    def now_us(self) -> int:
        return self.ll.now_us

    def _address(self, own_address_type: int):
        return (
            self.controller.random_address
            if hci.OwnAddressType(own_address_type).uses_random_fallback
            else self.controller.public_address
        )

    @property
    def scan_parameters(self):
        return self.ll.discovery.scan_parameters

    @property
    def host_channel_map(self):
        return self.ll.host_channel_map
