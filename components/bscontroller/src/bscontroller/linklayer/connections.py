# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The connection role: its contexts, events and shared-radio reservations."""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from typing import TYPE_CHECKING

from bscontroller.address import AddressType
from bscontroller.linklayer import (
    LEGACY_ADVERTISING_HANDLE,
    LL_CONN_INTERVAL_UNIT_US,
)
from bscontroller.linklayer.connection import Connection
from bscontroller.linklayer.resource import PendingOperation
from bscontroller.linklayer.scheduler import RadioPriority, RadioReservation
from bscontroller.linklayer.state import Role
from bscontroller.linklayer.timing import split_fixed_time
from bscontroller.radio.base import RADIO_SWITCH_TIME_US

if TYPE_CHECKING:
    from collections.abc import Callable

    from bscontroller.address import Address
    from bscontroller.linklayer.link import RadioLink
    from bscontroller.linklayer.results import ConnectionAccepted


def connection_window(connection: Connection) -> RadioReservation:
    """Protect the first packet exchange at each scheduled connection anchor."""
    subrating = connection.controls.subrating
    index = connection.next_scheduled_event
    period = connection.event_interval_fixed_us
    anchor, phase = connection.project_anchor(index - connection.event_index)
    start = anchor
    duration = connection.first_exchange_us()
    anchor_uncertainty = 0
    if connection.role == Role.PERIPHERAL:
        widening = connection.receive_widening_at(anchor)
        start -= widening
        # The Central can start as late as the end of the widened RX window.
        anchor_uncertainty = 2 * widening + connection.receive_window_us
        duration += anchor_uncertainty
    elif not connection.established:
        duration = max(
            duration, connection.parameters.window_size * LL_CONN_INTERVAL_UNIT_US
        )
    # An outstanding Frame Space request or a long ACL packet can make the
    # unconstrained exchange estimate larger than the event it protects.
    own_interval, _ = split_fixed_time(period + phase)
    duration = min(
        duration + connection.event_guard_us, own_interval + anchor_uncertainty
    )
    # During a change or a continuation burst, protect the temporary extra
    # radio slots. The periodic reservation then follows the committed phase.
    schedule = subrating.schedule
    regular = schedule.next_event(index) == index
    if regular and subrating.transition is None and connection.controls.pending is None:
        period *= schedule.factor
    interval, fraction = split_fixed_time(period)
    return RadioReservation(
        start - RADIO_SWITCH_TIME_US,
        duration + RADIO_SWITCH_TIME_US,
        interval,
        interval_fraction=fraction,
        start_fraction=phase,
    )


class ConnectionManager:
    def __init__(
        self,
        link: RadioLink,
        *,
        available_handles: Callable[[], Iterator[int]],
        free_handle_count: Callable[[], int],
    ):
        self.link = link
        self._available_handles = available_handles
        self._free_handle_count = free_handle_count
        self.contexts: dict[int, Connection] = {}

    def allocate_handle(self) -> int:
        """Allocate the LL identity; HCI only serializes the assigned handle."""
        return next(self._available_handles())

    def find_connection(self, handle: int) -> Connection | None:
        return self.contexts.get(handle)

    def has_capacity(self) -> bool:
        return (
            len(self.contexts) < self.link.config.max_connections
            and self._free_handle_count() > 0
        )

    def can_accept(self, peer: Address) -> bool:
        peer = self.link.privacy.identity(peer)
        if peer is None:
            return False
        return self.has_capacity() and not any(
            (
                self.link.privacy.identity(connection.peer, remember=False)
                if connection.peer.is_resolvable
                else connection.peer
            )
            == peer
            for connection in self.contexts.values()
        )

    def release(self, connection: Connection) -> bool:
        """Release only the current owner, even if an old handle has been reused."""
        if self.contexts.get(connection.handle) is not connection:
            return False
        connection.closed = True
        del self.contexts[connection.handle]
        return True

    def reset(self) -> None:
        for connection in self.contexts.values():
            connection.closed = True
        self.contexts.clear()

    def create(
        self,
        result: ConnectionAccepted,
        *,
        advertising_handle: int | None,
        completed_events: int | None,
        pawr_handle: int | None,
    ) -> Connection:
        link = self.link
        connection = Connection(
            link,
            result.parameters,
            link.privacy.identity(result.peer) or result.peer,
            result.role,
            result.end_us,
            csa2=result.csa2,
            self_address=result.self_address,
            window_delay_us=result.window_delay_us,
            phy=result.phy,
        )
        if advertising_handle not in (None, LEGACY_ADVERTISING_HANDLE):
            connection.advertising_handle = advertising_handle
            connection.advertising_events = completed_events
        connection.pawr_advertising_handle = pawr_handle
        if result.pawr_sync is not None:
            connection.pawr_sync_handle = result.pawr_sync.handle
        self.contexts[connection.handle] = connection
        connection.local_rpa = result.local_rpa
        connection.peer_rpa = (
            result.peer
            if result.peer.is_resolvable
            and connection.peer.address_type
            in (AddressType.PUBLIC_IDENTITY, AddressType.RANDOM_IDENTITY)
            else None
        )
        connection.report_created()
        return connection

    def update(self) -> None:
        for connection in list(self.contexts.values()):
            connection.skip_missed_events()

    def prepare(self) -> list[PendingOperation]:
        return [
            PendingOperation(
                connection.next_operation_us - RADIO_SWITCH_TIME_US,
                RadioPriority.CONNECTION,
                connection,
                partial(self.run, connection),
                connection.last_event_us,
                partial(connection_window, connection),
            )
            for connection in self.contexts.values()
        ]

    @property
    def next_acl_flush_us(self) -> int | None:
        return min(
            (
                deadline
                for connection in self.contexts.values()
                if (deadline := connection.next_acl_flush_us) is not None
            ),
            default=None,
        )

    def expire_acl(self) -> None:
        for connection in tuple(self.contexts.values()):
            connection.expire_acl()

    async def run(self, connection: Connection) -> None:
        await connection.run_event(radio_until_us=self.link.resource.grant.deadline_us)
