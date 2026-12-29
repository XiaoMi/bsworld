# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Address privacy state and clocks (Core Vol 6, Part B, 1.3.2 and 4.7)."""

import random
from types import SimpleNamespace

import pytest

from bscontroller.address import Address, AddressType
from bscontroller.errors import ErrorCode
from bscontroller.linklayer.privacy import Privacy, address_hash, resolves

PEER = Address('C0:11:22:33:44:55')
PEER_IRK = bytes.fromhex('ec0234a357c8ad05341010a60a397d9b')[::-1]
LOCAL_IRK = bytes.fromhex('00112233445566778899aabbccddeeff')


@pytest.fixture
def privacy():
    link = SimpleNamespace(
        random=random.Random(19),
        now_us=0,
        config=SimpleNamespace(resolving_list_size=2),
        advertisers={},
        scan=None,
        initiating=None,
        sync=None,
    )
    return Privacy(link)


def test_core_ah_vector():
    """The ah function reproduces the spec sample and drives RPA resolution (Vol 3, Part
    H, D.7).
    """
    prand = bytes.fromhex('708194')[::-1]
    hashed = address_hash(PEER_IRK, prand)
    assert hashed == bytes.fromhex('0dfbaa')[::-1]
    address = Address(hashed + prand)
    assert resolves(address, PEER_IRK)
    assert not resolves(address, bytes(16))
    assert not resolves(Address(bytes(address), AddressType.PUBLIC_DEVICE), PEER_IRK)


@pytest.mark.parametrize(
    'address,status',
    [
        ('C0:11:22:33:44:55', ErrorCode.SUCCESS),
        ('40:11:22:33:44:55', ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        ('00:11:22:33:44:55', ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        ('80:11:22:33:44:55', ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
    ],
    ids=['static', 'resolvable', 'non-resolvable', 'reserved'],
)
def test_random_identity_must_be_static(privacy, address, status):
    """A random identity address must be a static device address (Vol 4, Part E, 7.8.38;
    Vol 6, Part B, 1.3.2, Table 1.2).
    """
    identity = Address(address, AddressType.RANDOM_DEVICE)
    assert privacy.add(identity, PEER_IRK, LOCAL_IRK) == status
    assert (privacy.remove(identity) == ErrorCode.SUCCESS) == (status == 0)


def test_capacity_duplicates_and_removal(privacy):
    """The resolving list enforces capacity, unique IRKs and known entries (Vol 4, Part
    E, 7.8.38-7.8.40).
    """
    assert privacy.add(PEER, PEER_IRK, LOCAL_IRK) == 0
    other = Address('C0:11:22:33:44:66')
    assert privacy.add(other, PEER_IRK, LOCAL_IRK) != 0
    assert privacy.remove(other) == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
    assert privacy.add(other, bytes(16), bytes(16)) == 0
    assert privacy.add(Address('C0:11:22:33:44:77'), bytes(16), bytes(16)) == 7
    assert privacy.remove(PEER) == 0
    assert privacy.remove(None) == 0
    assert privacy.remove(other) == 2


def test_resolve_mode_and_disable_are_independent(privacy):
    """Verify that Network Privacy Mode rejects a peer's identity address even while
    address resolution is disabled, and that RPAs resolve only while resolution is
    enabled, in either privacy mode (Vol 4, Part E, 7.8.44, 7.8.77; Vol 6, Part B, 4.7).
    """
    privacy.add(PEER, PEER_IRK, LOCAL_IRK)
    # Network privacy rejects the identity even while resolution is disabled.
    assert privacy.identity(PEER) is None
    assert privacy.set_mode(PEER, 1) == 0
    assert privacy.identity(PEER) == PEER
    rpa = privacy._generate(PEER_IRK)
    assert privacy.identity(rpa).address_type == AddressType.RANDOM_DEVICE
    privacy.set_enabled(1)
    resolved = privacy.identity(rpa)
    assert resolved == PEER and resolved.address_type == AddressType.RANDOM_IDENTITY
    privacy.set_mode(PEER, 0)
    assert privacy.identity(rpa) == PEER
    assert privacy.identity(PEER) is None
    privacy.set_enabled(0)
    assert privacy.identity(rpa) == rpa


def test_rpa_lifetime_and_reset(privacy):
    """Verify that a generated local RPA is kept until the RPA timeout expires and then
    replaced, and that reset restores the default state and timeout range (Vol 4, Part
    E, 7.8.45; Vol 6, Part B, 1.3.2).
    """
    privacy.add(PEER, PEER_IRK, LOCAL_IRK)
    assert privacy.set_timeout(1, 2) == 0
    address = privacy.local_address(2, Address.ANY, PEER)
    assert resolves(address, LOCAL_IRK)
    assert privacy.read_rpa(PEER, local=True) == (0, address)
    privacy.link.now_us = 999_999
    assert privacy.local_address(2, Address.ANY, PEER) == address
    privacy.link.now_us = 2_000_000
    renewed = privacy.local_address(2, Address.ANY, PEER)
    assert renewed != address and resolves(renewed, LOCAL_IRK)
    privacy.reset()
    assert not privacy.enabled
    assert privacy.read_rpa(PEER, local=True)[0] == 2
    assert (privacy.minimum_timeout_s, privacy.maximum_timeout_s) == (480, 900)


def test_target_must_resolve_with_same_records_local_irk(privacy):
    """A directed TargetA must resolve with the advertiser's record local IRK (Vol 6,
    Part B, 4.7).
    """
    privacy.add(PEER, PEER_IRK, LOCAL_IRK)
    privacy.set_enabled(1)
    peer_rpa = privacy._generate(PEER_IRK)
    target = privacy._generate(LOCAL_IRK)
    assert privacy.accept_target(target, Address.ANY, peer_rpa)
    assert not privacy.accept_target(
        privacy._generate(bytes(range(16))), Address.ANY, peer_rpa
    )
    privacy.set_enabled(0)
    assert not privacy.accept_target(target, Address.ANY, peer_rpa)


@pytest.mark.parametrize('role', ['advertising', 'scan', 'initiating', 'sync'])
def test_resolver_command_exclusion(privacy, role):
    """Resolving-list commands are disallowed while a privacy role is active (Vol 4,
    Part E, 7.8.38, 7.8.40, 7.8.44, 7.8.77).
    """
    privacy.add(PEER, PEER_IRK, LOCAL_IRK)
    if role == 'advertising':
        privacy.link.advertisers[0] = SimpleNamespace(enabled=True)
    elif role == 'sync':
        privacy.link.sync = SimpleNamespace(established=False)
    else:
        setattr(privacy.link, role, object())
    # Set Enable is excluded even if resolution is currently disabled.
    assert privacy.set_enabled(1) == ErrorCode.COMMAND_DISALLOWED_ERROR
    privacy.enabled = True
    assert privacy.add(PEER, PEER_IRK, LOCAL_IRK) == 0x0C
    assert privacy.remove(None) == 0x0C
    assert privacy.set_mode(PEER, 1) == 0x0C


def test_established_periodic_sync_does_not_lock_list(privacy):
    """An established periodic sync does not lock the resolving list (Vol 4, Part E,
    7.8.38, 7.8.44).
    """
    privacy.link.sync = SimpleNamespace(established=True)
    assert privacy.set_enabled(1) == 0
    assert privacy.add(PEER, PEER_IRK, LOCAL_IRK) == 0


@pytest.mark.parametrize('minimum,maximum', [(0, 1), (2, 1), (1, 3601)])
def test_invalid_timeout_preserves_previous_range(privacy, minimum, maximum):
    """An invalid RPA timeout range is rejected and the old range is kept (Vol 4, Part
    E, 7.8.45).
    """
    assert privacy.set_timeout(minimum, maximum) == 0x12
    assert (privacy.minimum_timeout_s, privacy.maximum_timeout_s) == (480, 900)


def test_read_rpa_does_not_expose_a_mutable_cached_address(privacy):
    """Reading an RPA returns a copy, not the cached address (Vol 4, Part E, 7.8.43)."""
    privacy.add(PEER, PEER_IRK, LOCAL_IRK)
    generated = privacy.local_address(2, Address.ANY, PEER)
    status, observed = privacy.read_rpa(PEER, local=True)
    assert status == 0
    observed.address_bytes = bytes(6)
    assert privacy.read_rpa(PEER, local=True)[1] == generated


def test_address_selection_retains_generation_provenance(privacy):
    """Local address selection reports whether the Controller generated it (Vol 4, Part
    E, 7.7.65.10).
    """
    privacy.add(PEER, PEER_IRK, LOCAL_IRK)
    address, generated = privacy.select_local_address(2, Address.ANY, PEER)
    assert generated and resolves(address, LOCAL_IRK)
    # Identical bits supplied by the Host still use a non-generated address.
    assert privacy.select_local_address(1, address, PEER) == (address, False)
