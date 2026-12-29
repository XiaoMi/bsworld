# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise individual role managers and their wiring on a real RadioLink."""

from __future__ import annotations

import random
from types import SimpleNamespace

from bscontroller.address import Address
from bscontroller.config import ControllerConfig
from bscontroller.errors import ErrorCode
from bscontroller.linklayer.advertiser import AdvertisingManager
from bscontroller.linklayer.broadcast import BroadcastManager
from bscontroller.linklayer.cig import CigManager
from bscontroller.linklayer.discovery import Advertising
from bscontroller.linklayer.iso import IsoDataPaths
from bscontroller.linklayer.link import RadioLink
from bscontroller.linklayer.resource import RadioResourceManager


def test_advertising_manager_works_with_minimal_protocol_fakes() -> None:
    radio = SimpleNamespace(now_us=1_000)
    resource = RadioResourceManager(lambda: radio.now_us, lambda _: [])
    link = SimpleNamespace(
        radio=radio,
        resource=resource,
        listener=SimpleNamespace(),
        privacy=SimpleNamespace(),
        accept_list=set(),
        public_address=Address('C0:FF:EE:00:00:01/P'),
        random=random.Random(7),
        new_access_address=lambda: 0x11223344,
    )
    broadcast = SimpleNamespace(host_channel_map=0x0000001F_FFFFFFFF)
    manager = AdvertisingManager(
        link, connections=SimpleNamespace(), broadcast=broadcast
    )
    item = Advertising(Address('F0:F1:F2:00:00:01/P'), handle=1, extended=True)
    manager.publish(item)
    manager.start(item)
    assert item.address == Address('C0:FF:EE:00:00:01/P')

    manager.set_periodic_enabled(item, True, interval=80)
    assert item.periodic_enabled
    assert item.periodic_aa == 0x11223344
    assert item.periodic_channel_map == broadcast.host_channel_map


def test_broadcast_capacity_accounts_for_free_connection_handles() -> None:
    radio = SimpleNamespace(now_us=0)
    resource = RadioResourceManager(lambda: radio.now_us, lambda _: [])
    listener = SimpleNamespace()
    iso = IsoDataPaths(listener)  # type: ignore[arg-type]

    link = SimpleNamespace(
        radio=radio,
        listener=listener,
        resource=resource,
        config=ControllerConfig(max_bigs=2, max_bis=4),
        random=random.Random(3),
        sleep_clock_accuracy=50,
        available_connection_handles=lambda: iter((10, 11, 12)),
        free_connection_handle_count=lambda: 3,
    )
    broadcast = BroadcastManager(link, iso, peers=SimpleNamespace())
    assert broadcast.sleep_clock_accuracy == 50
    assert broadcast.has_capacity(3)
    assert not broadcast.has_capacity(4)
    assert broadcast.allocate_handles(2) == (10, 11)


def test_cig_checks_host_support_before_looking_up_a_connection() -> None:
    link = SimpleNamespace(
        radio=SimpleNamespace(), listener=SimpleNamespace(), host_supports_cis=False
    )
    connections = SimpleNamespace(find_connection=lambda handle: None)
    cig = CigManager(link, IsoDataPaths(link.listener), connections=connections)
    assert cig.create_cis(((20, 1),)) == ErrorCode.COMMAND_DISALLOWED_ERROR

    link.host_supports_cis = True
    assert cig.create_cis(((20, 1),)) == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR


def test_radiolink_roles_coordinate_channel_map_and_access_addresses() -> None:
    radio = SimpleNamespace(now_us=1_000)
    listener = SimpleNamespace(trace=lambda msg: None)
    link = RadioLink(radio, listener)  # type: ignore[arg-type]
    roles = link.roles

    roles.host_channel_map = 0x0000000F_000000FF
    item = Advertising(Address('F0:F1:F2:00:00:01/P'), handle=2, extended=True)
    roles.advertising.publish(item)
    roles.advertising.set_periodic_enabled(item, True, interval=80)

    assert item.periodic_channel_map == roles.host_channel_map
    assert item.periodic_aa in link.used_access_addresses()
    assert roles.find_advertiser(2) is item
    assert roles.broadcast.allocate_handles(2) == (0x0001, 0x0002)
