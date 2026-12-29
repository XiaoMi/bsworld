# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The composition root of the radio roles and their shared-radio reservations."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING

from bscontroller.linklayer import LL_DATA_CHANNEL_MAP_ALL
from bscontroller.linklayer.advertiser import AdvertisingManager
from bscontroller.linklayer.broadcast import BroadcastManager
from bscontroller.linklayer.cig import CigManager
from bscontroller.linklayer.connection import Connection
from bscontroller.linklayer.connections import ConnectionManager, connection_window
from bscontroller.linklayer.features import LeFeatureMask
from bscontroller.linklayer.initiating_radio import pawr_connect
from bscontroller.linklayer.iso import IsoDataPaths
from bscontroller.linklayer.resource import PendingOperation
from bscontroller.linklayer.scanning import ScanningManager
from bscontroller.linklayer.scheduler import RadioReservation
from bscontroller.linklayer.synchronization import SynchronizationManager
from bscontroller.linklayer.synchronization_radio import pawr_accept

if TYPE_CHECKING:
    from collections.abc import Callable

    from bscontroller.address import Address
    from bscontroller.linklayer.discovery import Advertising, Initiating, PeriodicSync
    from bscontroller.linklayer.link import RadioLink
    from bscontroller.linklayer.results import ConnectionAccepted
    from bscontroller.radio.base import Received


# Core Vol 4, Part E, 5.3.1 reserves handles above 0x0EFF. Start at one
# to keep this implementation's existing, human-facing handle convention.
LL_CONNECTION_HANDLE_MAX = 0x0EFF


class LinkRoles:
    """Wire the radio roles and commit exchanges that change more than one role."""

    def __init__(self, link: RadioLink):
        self._link = link
        self.host_channel_map = LL_DATA_CHANNEL_MAP_ALL
        self._pending_response: ConnectionAccepted | None = None
        self.connections = ConnectionManager(
            link,
            available_handles=self.available_connection_handles,
            free_handle_count=self.free_connection_handle_count,
        )
        self.synchronization = SynchronizationManager(
            link,
            accept_connection=partial(pawr_accept, link),
            observe_big_info=lambda sync, acad, start_us: self.broadcast.observed_info(
                sync, acad, start_us
            ),
        )
        self.scanning = ScanningManager(link, self.synchronization.scan_disabled)
        self.advertising = AdvertisingManager(
            link.radio,
            link.resource,
            link.listener,
            link.privacy,
            random=link.random,
            public_address=lambda: link.public_address,
            accept_list=link.accept_list,
            new_access_address=link.new_access_address,
            transmit=link.transmit,
            receive_response=link.receive_response,
            with_radiative_power=link.with_radiative_power,
            trace=link.trace,
            pending_initiation=self.scanning.pawr_initiating,
            connect=partial(pawr_connect, link),
            can_accept_connection=self.connections.can_accept,
            accept_connection=self.accepted,
            committing_connect_response=self.committing_connect_response,
            channel_map=lambda: self.host_channel_map,
            big_info=lambda handle, start_us: self.broadcast.advertising_info(
                handle, start_us
            ),
        )
        self.iso = IsoDataPaths(link.listener)
        self.broadcast = BroadcastManager(
            link.radio,
            link.listener,
            self.iso,
            resource=link.resource,
            config=link.config,
            random=link.random,
            sleep_clock_accuracy=lambda: link.sleep_clock_accuracy,
            transmit=link.transmit,
            used_access_addresses=link.used_access_addresses,
            available_handles=self.available_connection_handles,
            free_handle_count=self.free_connection_handle_count,
            find_advertiser=self.advertising.contexts.get,
            set_big_info=self.advertising.set_big_info,
            find_sync=self.synchronization.active.get,
            channel_map=lambda: self.host_channel_map,
        )
        self.cig = CigManager(
            link.radio,
            link.listener,
            self.iso,
            available_handles=self.available_connection_handles,
            find_connection=self.connections.contexts.get,
            host_supports_cis=lambda: bool(
                link.features & LeFeatureMask.CONNECTED_ISOCHRONOUS_STREAM
            ),
            new_access_address=partial(link.new_access_address, minimum_distance=2),
            used_access_addresses=link.used_access_addresses,
        )

    def _used_connection_handles(self) -> set[int]:
        return (
            self.connections.contexts.keys()
            | self.broadcast.connection_handles()
            | self.cig.connection_handles()
            | self.iso.connection_handles()
        )

    def available_connection_handles(self) -> Iterator[int]:
        """Return free LL handles, including reservations for pending ISO links."""
        used = self._used_connection_handles()
        return (
            handle
            for handle in range(1, LL_CONNECTION_HANDLE_MAX + 1)
            if handle not in used
        )

    def free_connection_handle_count(self) -> int:
        return LL_CONNECTION_HANDLE_MAX - len(self._used_connection_handles())

    # -- Advertising / connection coordination -------------------------------

    def pending_pawr_initiation(
        self, item: Advertising, subevent: int
    ) -> Initiating | None:
        return self.scanning.pawr_initiating(item, subevent)

    async def connect_pawr(
        self, item: Advertising, initiating: Initiating, channel: int, start_us: int
    ) -> None:
        await pawr_connect(self._link, item, initiating, channel, start_us)

    async def accept_pawr_connection(
        self, sync: PeriodicSync, channel: int, received: Received
    ) -> None:
        await pawr_accept(self._link, sync, channel, received)

    def can_accept_connection(self, peer: Address) -> bool:
        return self.connections.can_accept(peer)

    # -- Advertising / BIG / periodic-sync coordination ----------------------

    def advertising_big_info(self, handle: int, start_us: int) -> bytes:
        return self.broadcast.advertising_info(handle, start_us)

    def find_advertiser(self, handle: int) -> Advertising | None:
        return self.advertising.contexts.get(handle)

    def set_big_info(
        self, item: Advertising, data: bytes, periodic_interval: int | None
    ) -> None:
        self.advertising.set_big_info(item, data, periodic_interval)

    def find_sync(self, handle: int) -> PeriodicSync | None:
        return self.synchronization.active.get(handle)

    def observe_big_info(self, sync: PeriodicSync, acad: bytes, start_us: int) -> None:
        self.broadcast.observed_info(sync, acad, start_us)

    @contextmanager
    def committing_connect_response(
        self, result: ConnectionAccepted
    ) -> Iterator[Callable[[], bool]]:
        """Commit the connection that the AUX_CONNECT_RSP being sent accepts.

        Its TX completion creates the Peripheral even if the Host has stopped
        the set meanwhile. Yields whether the response still commits: only a
        Reset withdraws it. This is a commit, not the set's lifetime, which
        ``AdvertisingManager.current`` checks.
        """
        assert result.advertiser is not None
        assert self.advertising.current(result.advertiser)
        handle = result.advertiser.handle
        self._pending_response = result
        try:
            yield lambda: self._pending_response is result
            if self._pending_response is result:
                self.accepted(result, response_handle=handle)
        finally:
            self._pending_response = None

    def accepted(
        self, result: ConnectionAccepted, *, response_handle: int | None = None
    ) -> Connection | None:
        """Commit a validated connection exchange before publishing its outcome."""
        # An asynchronous RF exchange may have yielded to another allocation.
        if not self.connections.has_capacity():
            return None
        item = result.advertiser
        advertising_handle = response_handle
        completed_events = None
        if result.pawr_sync is not None and not self.synchronization.synchronized(
            result.pawr_sync
        ):
            return None
        if item is not None:
            if response_handle is None:
                if not self.advertising.current(item) or not item.enabled:
                    return None
                advertising_handle = item.handle
                completed_events = item.events
            elif self.advertising.event_current(item):
                # Only the original event can terminate its advertising set
                # and report its completed-event count (Vol 4, Part E, 7.7.65.18).
                completed_events = item.events
        if result.initiator is not None:
            # A delayed RF result cannot cancel a newer Host initiation request.
            if not self.scanning.current(result.initiator):
                return None
            self.scanning.cancel_initiating()
        if item is not None and completed_events is not None:
            self.advertising.stop(item, event_completed=True)
        return self.connections.create(
            result,
            advertising_handle=advertising_handle,
            completed_events=completed_events,
            pawr_handle=(
                result.pawr_advertiser.handle
                if result.pawr_advertiser is not None
                else None
            ),
        )

    def reset(self) -> None:
        # TX may return after Reset; its old exchange can no longer commit.
        self._pending_response = None
        self.broadcast.reset()
        self.cig.reset()
        self.iso.reset()
        self.connections.reset()
        self.advertising.clear()
        self.host_channel_map = LL_DATA_CHANNEL_MAP_ALL
        self.scanning.reset()
        self.synchronization.reset()

    def update(self) -> None:
        """Apply the role changes due now, such as expiries and missed events."""
        self.connections.update()
        self.advertising.update()
        self.broadcast.update()
        self.cig.update()

    def prepare(self) -> list[PendingOperation]:
        """Every role's next radio work; it changes no role state."""
        return [
            *self.connections.prepare(),
            *self.advertising.prepare(),
            *self.synchronization.prepare(),
            *self.broadcast.prepare(),
            *self.cig.prepare(),
        ]

    def reservations(self, exclude: object = None) -> list[RadioReservation]:
        reservations = [
            connection_window(item)
            for item in self.connections.contexts.values()
            if item is not exclude
        ]
        reservations.extend(self.advertising.reservations(exclude))
        reservations.extend(self.synchronization.reservations(exclude))
        reservations.extend(self.broadcast.reservations(exclude))
        reservations.extend(self.cig.reservations(exclude))
        return reservations
