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
