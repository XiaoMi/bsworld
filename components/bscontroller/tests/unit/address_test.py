# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Bluetooth Address parsing and equality semantics."""

from __future__ import annotations

import pytest

from bscontroller import hci
from bscontroller.address import Address, AddressType
from tests.unit.hci.harness import HciHarness


def test_address_parses_only_complete_public_suffix():
    public = Address('11:22:33:44:55:66/P')
    assert public.address_type == AddressType.PUBLIC_DEVICE
    assert public.is_public and not public.is_random

    compact = Address('112233445566/P')
    assert compact == public
    assert hash(compact) == hash(public)

    with pytest.raises(ValueError):
        Address('112233445566XP')


def test_address_equality_separates_special_types_from_random_family():
    zero = bytes(6)
    pub_dev = Address(zero, AddressType.PUBLIC_DEVICE)
    pub_id = Address(zero, AddressType.PUBLIC_IDENTITY)
    rnd_dev = Address(zero, AddressType.RANDOM_DEVICE)
    rnd_id = Address(zero, AddressType.RANDOM_IDENTITY)
    anon = Address(zero, AddressType.ANONYMOUS)
    unresolved = Address(zero, AddressType.UNABLE_TO_RESOLVE)

    assert pub_dev == pub_id and hash(pub_dev) == hash(pub_id)
    assert rnd_dev == rnd_id and hash(rnd_dev) == hash(rnd_id)
    assert pub_dev != rnd_dev

    assert not anon.is_public and not anon.is_random
    assert not unresolved.is_public and not unresolved.is_random
    assert anon != rnd_dev and anon != rnd_id and anon != pub_dev
    assert unresolved != rnd_dev and unresolved != rnd_id and unresolved != pub_dev
    assert anon != unresolved
    assert anon == Address(zero, AddressType.ANONYMOUS)
    assert hash(anon) == hash(Address(zero, AddressType.ANONYMOUS))
    assert unresolved == Address(zero, AddressType.UNABLE_TO_RESOLVE)


def test_filter_accept_list_keeps_anonymous_entry_distinct_from_zero_random():
    harness = HciHarness()
    try:
        zero_random = Address(bytes(6), AddressType.RANDOM_DEVICE)
        harness.cmd(
            hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(
                AddressType.ANONYMOUS, Address(bytes(6), AddressType.ANONYMOUS)
            )
        )
        harness.cmd(
            hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(
                AddressType.RANDOM_DEVICE, zero_random
            )
        )
        assert len(harness.link.accept_list) == 2

        harness.cmd(
            hci.HCI_LE_Remove_Device_From_Filter_Accept_List_Command(
                AddressType.RANDOM_DEVICE, zero_random
            )
        )
        assert harness.link.accept_list == {Address(bytes(6), AddressType.ANONYMOUS)}

        harness.cmd(
            hci.HCI_LE_Remove_Device_From_Filter_Accept_List_Command(
                AddressType.ANONYMOUS, Address(bytes(6), AddressType.ANONYMOUS)
            )
        )
        assert not harness.link.accept_list
    finally:
        harness.close()
