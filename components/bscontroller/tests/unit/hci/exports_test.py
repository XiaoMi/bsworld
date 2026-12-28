# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Public API export boundary checks for bscontroller.hci."""

from __future__ import annotations

import inspect

from bscontroller import hci


def test_hci_exports_expected_symbols_without_internal_leaks():
    for expected in (
        'Address',
        'AddressType',
        'H4Parser',
        'HCI_AclDataPacket',
        'HCI_Command',
        'HCI_Event',
        'HCI_IsoDataPacket',
        'HCI_Packet',
        'HCI_Reset_Command',
        'LeFeature',
        'LeFeatureMask',
        'OwnAddressType',
        'Role',
    ):
        assert expected in hci.__all__
        assert hasattr(hci, expected)

    for leaked in (
        'Any',
        'Callable',
        'ClassVar',
        'FieldMetadata',
        'FieldSpec',
        'Fields',
        'Generic',
        'Iterable',
        'STATUS_SPEC',
        'Self',
        'Sequence',
        'SpecableEnum',
        'SpecableFlag',
        'SupportsBytes',
        'TypeVar',
        'annotations',
        'bit_flags_to_strings',
        'cast',
        'collections',
        'color',
        'dataclasses',
        'enum',
        'field',
        'functools',
        'key_with_value',
        'logger',
        'logging',
        'metadata',
        'name_or_number',
        'struct',
        'utils',
    ):
        assert leaked not in hci.__all__
        assert not hasattr(hci, leaked)

    for name in hci.__all__:
        value = getattr(hci, name)
        assert not inspect.ismodule(value), f'{name} leaked a module'


def test_hci_packet_registries_and_dispatch_round_trip():
    assert len(hci.HCI_Command.command_classes) > 0
    for op_code, command_cls in hci.HCI_Command.command_classes.items():
        assert command_cls.op_code == op_code

    assert len(hci.HCI_Event.event_classes) > 0
    for event_code, event_cls in hci.HCI_Event.event_classes.items():
        assert event_cls.event_code == event_code

    assert len(hci.HCI_LE_Meta_Event.subevent_classes) > 0
    for subevent_code, event_cls in hci.HCI_LE_Meta_Event.subevent_classes.items():
        assert event_cls.subevent_code == subevent_code

    reset = hci.HCI_Packet.from_bytes(bytes(hci.HCI_Reset_Command()))
    assert isinstance(reset, hci.HCI_Reset_Command)

    vendor = hci.HCI_Packet.from_bytes(bytes(hci.HCI_Vendor_Event(data=b'\xaa\xbb')))
    assert isinstance(vendor, hci.HCI_Vendor_Event)
    assert vendor.data == b'\xaa\xbb'

    acl = hci.HCI_Packet.from_bytes(
        bytes(hci.HCI_AclDataPacket(0x0001, 0, 0, 2, b'\x01\x02'))
    )
    assert isinstance(acl, hci.HCI_AclDataPacket)
    assert acl.data == b'\x01\x02'
