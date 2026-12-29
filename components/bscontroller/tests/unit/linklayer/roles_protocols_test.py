# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Structural protocol and isolated-DI tests for LinkRoles managers."""

from __future__ import annotations

import inspect
import random
from contextlib import nullcontext
from types import SimpleNamespace

from bscontroller.address import Address
from bscontroller.config import ControllerConfig
from bscontroller.errors import ErrorCode
from bscontroller.linklayer import LL_DATA_CHANNEL_MAP_ALL
from bscontroller.linklayer.advertiser import AdvertisingManager
from bscontroller.linklayer.broadcast import BroadcastManager
from bscontroller.linklayer.cig import CigManager
from bscontroller.linklayer.connections import ConnectionManager
from bscontroller.linklayer.discovery import Advertising
from bscontroller.linklayer.iso import IsoDataPaths
from bscontroller.linklayer.link import RadioLink
from bscontroller.linklayer.protocols import (
    AccessAddressAllocator,
    AdvertisingBroadcastPeer,
    AdvertisingConnectionPeer,
    AdvertisingLink,
    BigInfoObserver,
    BroadcastLink,
    BroadcastSyncPeer,
    CigLink,
    ConnectionLookup,
    HandleAllocator,
    LinkAllocator,
    PawrConnectionPeer,
    RadioTransport,
    ScanLifecyclePeer,
)
from bscontroller.linklayer.resource import RadioResourceManager
from bscontroller.linklayer.roles import LinkRoles
from bscontroller.linklayer.scanning import ScanningManager
from bscontroller.linklayer.synchronization import SynchronizationManager


def _protocol_members(protocol: type) -> set[str]:
    members: set[str] = set()
    for base in protocol.__mro__:
        if base.__module__ != AdvertisingLink.__module__:
            continue
        members.update(
            name
            for name, value in vars(base).items()
            if not name.startswith('_') and not isinstance(value, type)
        )
        members.update(
            name
            for name in base.__dict__.get('__annotations__', ())
            if not name.startswith('_')
        )
    return members


def test_role_managers_take_narrow_protocols_without_callable_parameters() -> None:
    expected = {
        AdvertisingManager: 3,
        BroadcastManager: 3,
        CigManager: 3,
        ConnectionManager: 1,
        SynchronizationManager: 3,
        ScanningManager: 2,
    }
    for manager_cls, max_params in expected.items():
        signature = inspect.signature(manager_cls.__init__)
        params = [
            param for name, param in signature.parameters.items() if name != 'self'
        ]
        assert len(params) == max_params, manager_cls.__name__
        for param in params:
            annotation = str(param.annotation)
            assert 'Callable' not in annotation, (
                f'{manager_cls.__name__}.{param.name} should use a Protocol, '
                f'not {annotation}'
            )


def test_radiolink_and_linkroles_directly_implement_all_narrow_protocols() -> None:
    link_protocols = (
        RadioTransport,
        AccessAddressAllocator,
        HandleAllocator,
        LinkAllocator,
        AdvertisingLink,
        BroadcastLink,
        CigLink,
    )
    roles_protocols = (
        HandleAllocator,
        AdvertisingConnectionPeer,
        PawrConnectionPeer,
        AdvertisingBroadcastPeer,
        BroadcastSyncPeer,
        BigInfoObserver,
    )
    for protocol in link_protocols:
        for member in _protocol_members(protocol):
            assert hasattr(RadioLink, member) or member in (
                'radio',
                'resource',
                'random',
                'listener',
                'privacy',
                'accept_list',
                'public_address',
                'config',
                'sleep_clock_accuracy',
            ), f'RadioLink missing {protocol.__name__}.{member}'

    for protocol in roles_protocols:
        for member in _protocol_members(protocol):
            assert hasattr(LinkRoles, member) or member == 'host_channel_map', (
                f'LinkRoles missing {protocol.__name__}.{member}'
            )

    for member in _protocol_members(ConnectionLookup):
        assert hasattr(ConnectionManager, member)
    for member in _protocol_members(ScanLifecyclePeer):
        assert hasattr(SynchronizationManager, member)


def test_advertising_manager_works_with_minimal_protocol_fakes() -> None:
    radio = SimpleNamespace(now_us=1_000)
    resource = RadioResourceManager(lambda: radio.now_us, lambda _: [])
    allocated_aas: list[int] = []

    class FakeAdvertisingLink:
        def __init__(self) -> None:
            self.radio = radio
            self.resource = resource
            self.listener = SimpleNamespace()
            self.privacy = SimpleNamespace()
            self.accept_list: set[Address] = set()
            self.public_address: Address | None = Address('C0:FF:EE:00:00:01/P')
            self.random = random.Random(7)
            self._next_aa = 0x11223344

        @property
        def now_us(self) -> int:
            return radio.now_us

        def trace(self, message) -> None:
            pass

        async def transmit(self, channel: int, pdu: bytes, **kwargs) -> int | None:
            return None

        async def receive_response(
            self, channel: int, transmit_end_us: int, phy=None, **kwargs
        ):
            return None

        def with_radiative_power(self, pdu):
            return pdu

        def new_access_address(self, *, exclude=(), minimum_distance: int = 1) -> int:
            aa = self._next_aa
            self._next_aa += 1
            allocated_aas.append(aa)
            return aa

        def used_access_addresses(self) -> set[int]:
            return set(allocated_aas)

    class FakeConnections:
        def pending_pawr_initiation(self, item, subevent):
            return None

        async def connect_pawr(self, item, initiating, channel, start_us) -> None:
            pass

        def can_accept_connection(self, peer) -> bool:
            return True

        def accepted(self, result, *, response_handle=None):
            return None

        def committing_connect_response(self, result):
            return nullcontext(lambda: True)

    class FakeBroadcast:
        host_channel_map = 0x0000001F_FFFFFFFF

        def advertising_big_info(self, handle: int, start_us: int) -> bytes:
            return b''

    manager = AdvertisingManager(
        FakeAdvertisingLink(),  # type: ignore[arg-type]
        connections=FakeConnections(),  # type: ignore[arg-type]
        broadcast=FakeBroadcast(),  # type: ignore[arg-type]
    )
    item = Advertising(Address('F0:F1:F2:00:00:01/P'), handle=1, extended=True)
    manager.publish(item)
    manager.start(item)
    assert item.address == Address('C0:FF:EE:00:00:01/P')

    manager.set_periodic_enabled(item, True, interval=80)
    assert item.periodic_enabled
    assert item.periodic_aa == 0x11223344
    assert item.periodic_channel_map == FakeBroadcast.host_channel_map


def test_broadcast_and_cig_managers_work_with_minimal_protocol_fakes() -> None:
    radio = SimpleNamespace(now_us=0)
    resource = RadioResourceManager(lambda: radio.now_us, lambda _: [])
    listener = SimpleNamespace()
    iso = IsoDataPaths(listener)  # type: ignore[arg-type]

    class FakeBroadcastLink:
        def __init__(self) -> None:
            self.radio = radio
            self.resource = resource
            self.listener = listener
            self.config = ControllerConfig(max_bigs=2, max_bis=4)
            self.random = random.Random(3)
            self.sleep_clock_accuracy = 50

        @property
        def now_us(self) -> int:
            return radio.now_us

        def trace(self, message) -> None:
            pass

        async def transmit(self, channel: int, pdu: bytes, **kwargs) -> int | None:
            return None

        async def receive_response(
            self, channel: int, transmit_end_us: int, phy=None, **kwargs
        ):
            return None

        def with_radiative_power(self, pdu):
            return pdu

        def available_connection_handles(self):
            return iter((10, 11, 12))

        def free_connection_handle_count(self) -> int:
            return 3

        def new_access_address(self, *, exclude=(), minimum_distance: int = 1) -> int:
            return 0x22334455

        def used_access_addresses(self) -> set[int]:
            return set()

    class FakeBroadcastPeers:
        host_channel_map = LL_DATA_CHANNEL_MAP_ALL

        def find_advertiser(self, handle: int):
            return None

        def set_big_info(self, item, data: bytes, periodic_interval: int | None):
            pass

        def find_sync(self, handle: int):
            return None

    broadcast = BroadcastManager(
        FakeBroadcastLink(),  # type: ignore[arg-type]
        iso,
        peers=FakeBroadcastPeers(),  # type: ignore[arg-type]
    )
    assert broadcast.sleep_clock_accuracy == 50
    assert broadcast.has_capacity(3)
    assert not broadcast.has_capacity(4)
    assert broadcast.allocate_handles(2) == (10, 11)

    class FakeCigLink:
        def __init__(self, *, supports_cis: bool) -> None:
            self.radio = radio
            self.listener = listener
            self._supports_cis = supports_cis

        @property
        def host_supports_cis(self) -> bool:
            return self._supports_cis

        def available_connection_handles(self):
            return iter((20, 21))

        def free_connection_handle_count(self) -> int:
            return 2

        def new_access_address(self, *, exclude=(), minimum_distance: int = 1) -> int:
            return 0x33445566

        def used_access_addresses(self) -> set[int]:
            return set()

    class FakeConnections:
        def find_connection(self, handle: int):
            return None

    cig_disabled = CigManager(
        FakeCigLink(supports_cis=False),  # type: ignore[arg-type]
        iso,
        connections=FakeConnections(),  # type: ignore[arg-type]
    )
    assert cig_disabled.create_cis(((20, 1),)) == ErrorCode.COMMAND_DISALLOWED_ERROR

    cig_enabled = CigManager(
        FakeCigLink(supports_cis=True),  # type: ignore[arg-type]
        iso,
        connections=FakeConnections(),  # type: ignore[arg-type]
    )
    assert (
        cig_enabled.create_cis(((20, 1),))
        == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
    )


def test_real_radiolink_linkroles_wiring_uses_no_wrapper_classes() -> None:
    radio = SimpleNamespace(now_us=0)
    listener = SimpleNamespace(trace=lambda msg: None)
    link = RadioLink(radio, listener)  # type: ignore[arg-type]
    roles = link.roles

    assert isinstance(roles, LinkRoles)
    assert roles.advertising.link is link
    assert roles.advertising.connections is roles
    assert roles.advertising.broadcast is roles
    assert roles.broadcast.link is link
    assert roles.broadcast.peers is roles
    assert roles.cig.link is link
    assert roles.cig.connections is roles.connections
    assert roles.connections.link is link
    assert roles.scanning.link is link
    assert roles.synchronization.link is link
