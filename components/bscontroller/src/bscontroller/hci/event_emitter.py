# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Masking and version selection for Controller-to-Host HCI events."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bscontroller import hci

if TYPE_CHECKING:
    from bscontroller.hci.controller import Controller


class EventEmitter:
    """Filter masked HCI events and select the newest enabled LE Meta version."""

    def __init__(self, controller: Controller):
        self.controller = controller

    def host_receives_le_event(self, subevent_code: int) -> bool:
        """Both the LE Meta event and its subevent must be enabled."""
        return bool(
            self.controller.event_mask & (1 << (hci.HCI_LE_META_EVENT - 1))
            and self.controller.le_event_mask & (1 << (subevent_code - 1))
        )

    def le_event_version(
        self, *versions: type[hci.HCI_LE_Meta_Event]
    ) -> type[hci.HCI_LE_Meta_Event] | None:
        """Select the latest enabled version (Core Vol 4, Part E, 4.8)."""
        return next(
            (
                event
                for event in versions
                if self.host_receives_le_event(event.subevent_code)
            ),
            None,
        )

    def emit(self, packet: hci.HCI_Event | None) -> bool:
        if packet is None:
            return False
        # Vol 4, Part E, 7.3.1, 7.3.69 and 7.8.1: masked events are not sent to the
        # Host.
        if isinstance(packet, hci.HCI_LE_Meta_Event):
            if not self.host_receives_le_event(packet.subevent_code):
                return False
        elif isinstance(
            packet,
            (
                hci.HCI_Disconnection_Complete_Event,
                hci.HCI_Encryption_Change_Event,
                hci.HCI_Encryption_Key_Refresh_Complete_Event,
                hci.HCI_Read_Remote_Version_Information_Complete_Event,
            ),
        ):
            if not self.controller.event_mask & (1 << (packet.event_code - 1)):
                return False
        elif isinstance(packet, hci.HCI_Authenticated_Payload_Timeout_Expired_Event):
            if not self.controller.event_mask_page_2 & (
                1 << (packet.event_code - hci.HCI_EVENT_MASK_PAGE_2_CODE_BASE)
            ):
                return False
        self.controller.send_event(packet)
        return True
