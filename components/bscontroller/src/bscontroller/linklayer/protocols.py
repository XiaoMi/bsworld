# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Narrow structural protocols shared between RadioLink, LinkRoles, and role managers.

``RadioLink`` implements the radio-transport and handle/address-allocation
protocols directly; ``LinkRoles`` implements the cross-role coordination
protocols directly without forwarding wrapper classes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterable, Iterator
    from contextlib import AbstractContextManager
    from random import Random

    from bscontroller.address import Address
    from bscontroller.config import ControllerConfig
    from bscontroller.linklayer.advertising_pdu import ExtendedPdu
    from bscontroller.linklayer.connection import Connection
    from bscontroller.linklayer.discovery import Advertising, Initiating, PeriodicSync
    from bscontroller.linklayer.listener import (
        AdvertisingListener,
        BroadcastListener,
        ConnectedIsoListener,
    )
    from bscontroller.linklayer.privacy import Privacy
    from bscontroller.linklayer.resource import RadioResourceManager
    from bscontroller.linklayer.results import ConnectionAccepted
    from bscontroller.radio.base import Phy, Radio, Received


# 1. Radio transmit/receive, power compensation, resource scheduling, and trace.
class RadioTransport(Protocol):
    @property
    def radio(self) -> Radio: ...

    @property
    def resource(self) -> RadioResourceManager: ...

    @property
    def random(self) -> Random: ...

    @property
    def now_us(self) -> int: ...

    def trace(self, message: str | Callable[[], str]) -> None: ...

    async def transmit(self, channel: int, pdu: bytes, **kwargs: Any) -> int | None: ...

    async def receive_response(
        self,
        channel: int,
        transmit_end_us: int,
        phy: Phy = ...,
        *,
        search_deadline_us: int | None = None,
        deadline_us: int | None = None,
        **parameters: Any,
    ) -> Received | None: ...

    def with_radiative_power(self, pdu: ExtendedPdu) -> ExtendedPdu: ...


# 2. Connection handle and Access Address allocation.
class AccessAddressAllocator(Protocol):
    def new_access_address(
        self, *, exclude: Iterable[int] = (), minimum_distance: int = 1
    ) -> int: ...

    def used_access_addresses(self) -> set[int]: ...


class HandleAllocator(Protocol):
    def available_connection_handles(self) -> Iterator[int]: ...

    def free_connection_handle_count(self) -> int: ...


class LinkAllocator(HandleAllocator, AccessAddressAllocator, Protocol):
    """Combined connection handle and Access Address allocation on RadioLink."""


# Narrow link views implemented directly by RadioLink for each role manager.
class AdvertisingLink(RadioTransport, AccessAddressAllocator, Protocol):
    @property
    def listener(self) -> AdvertisingListener: ...

    @property
    def privacy(self) -> Privacy: ...

    @property
    def accept_list(self) -> Container[Address]: ...

    @property
    def public_address(self) -> Address | None: ...


class BroadcastLink(RadioTransport, LinkAllocator, Protocol):
    @property
    def listener(self) -> BroadcastListener: ...

    @property
    def config(self) -> ControllerConfig: ...

    @property
    def sleep_clock_accuracy(self) -> int: ...


class CigLink(LinkAllocator, Protocol):
    @property
    def radio(self) -> Radio: ...

    @property
    def listener(self) -> ConnectedIsoListener: ...

    @property
    def host_supports_cis(self) -> bool: ...


# 3. Advertising and connection coordination.
class ConnectionLookup(Protocol):
    def find_connection(self, handle: int) -> Connection | None: ...


class AdvertisingConnectionPeer(Protocol):
    def pending_pawr_initiation(
        self, item: Advertising, subevent: int
    ) -> Initiating | None: ...

    async def connect_pawr(
        self, item: Advertising, initiating: Initiating, channel: int, start_us: int
    ) -> None: ...

    def can_accept_connection(self, peer: Address) -> bool: ...

    def accepted(
        self, result: ConnectionAccepted, *, response_handle: int | None = None
    ) -> Connection | None: ...

    def committing_connect_response(
        self, result: ConnectionAccepted
    ) -> AbstractContextManager[Callable[[], bool]]: ...


class PawrConnectionPeer(Protocol):
    async def accept_pawr_connection(
        self, sync: PeriodicSync, channel: int, received: Received
    ) -> None: ...


# 4. Advertising, BIG, and periodic synchronization coordination.
class AdvertisingBroadcastPeer(Protocol):
    host_channel_map: int

    def advertising_big_info(self, handle: int, start_us: int) -> bytes: ...


class BroadcastSyncPeer(Protocol):
    host_channel_map: int

    def find_advertiser(self, handle: int) -> Advertising | None: ...

    def set_big_info(
        self, item: Advertising, data: bytes, periodic_interval: int | None
    ) -> None: ...

    def find_sync(self, handle: int) -> PeriodicSync | None: ...


class BigInfoObserver(Protocol):
    def observe_big_info(
        self, sync: PeriodicSync, acad: bytes, start_us: int
    ) -> None: ...


class ScanLifecyclePeer(Protocol):
    def scan_disabled(self) -> None: ...


__all__ = [
    'AccessAddressAllocator',
    'AdvertisingBroadcastPeer',
    'AdvertisingConnectionPeer',
    'AdvertisingLink',
    'BigInfoObserver',
    'BroadcastLink',
    'BroadcastSyncPeer',
    'CigLink',
    'ConnectionLookup',
    'HandleAllocator',
    'LinkAllocator',
    'PawrConnectionPeer',
    'RadioTransport',
    'ScanLifecyclePeer',
]
