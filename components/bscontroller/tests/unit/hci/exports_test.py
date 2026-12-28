# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Public API export boundary checks for bscontroller.hci."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from bscontroller import hci
from bscontroller.hci import packets
from tests.unit.hci.harness import HciHarness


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


def test_hci_packet_submodules_define_static_all():
    packets_dir = Path(packets.__file__).parent
    for name in ('__init__', 'constants', 'codec', 'data', 'commands', 'events'):
        tree = ast.parse((packets_dir / f'{name}.py').read_text())
        all_nodes = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == '__all__'
                for target in node.targets
            )
        ]
        assert len(all_nodes) == 1, f'{name}.py must define a static __all__'
        exported = ast.literal_eval(all_nodes[0])
        assert isinstance(exported, list) and exported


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


def test_unhandled_async_and_sync_commands_keep_h4_reply_decoding():
    harness = HciHarness(unmask=False)
    try:
        async_opcodes = (
            hci.HCI_LE_CS_READ_REMOTE_SUPPORTED_CAPABILITIES_COMMAND,
            hci.HCI_LE_CS_SECURITY_ENABLE_COMMAND,
            hci.HCI_LE_CS_READ_REMOTE_FAE_TABLE_COMMAND,
            hci.HCI_LE_CS_CREATE_CONFIG_COMMAND,
            hci.HCI_LE_CS_REMOVE_CONFIG_COMMAND,
            hci.HCI_LE_CS_PROCEDURE_ENABLE_COMMAND,
            hci.HCI_LE_CS_TEST_END_COMMAND,
        )
        for opcode in async_opcodes:
            harness.events.clear()
            harness.send(hci.HCI_Command(op_code=opcode))
            assert len(harness.events) == 1
            event = harness.events[0]
            assert isinstance(event, hci.HCI_Command_Status_Event)
            assert event.command_opcode == opcode
            assert event.status == hci.HCI_ErrorCode.UNKNOWN_HCI_COMMAND_ERROR

        sync_opcodes = (
            hci.HCI_CONFIGURE_DATA_PATH_COMMAND,
            hci.HCI_READ_LOCAL_SUPPORTED_CODECS_V2_COMMAND,
            hci.HCI_LE_READ_TRANSMIT_POWER_COMMAND,
            hci.HCI_LE_CS_READ_LOCAL_SUPPORTED_CAPABILITIES_COMMAND,
            hci.HCI_LE_CS_WRITE_CACHED_REMOTE_SUPPORTED_CAPABILITIES_COMMAND,
            hci.HCI_LE_CS_SET_DEFAULT_SETTINGS_COMMAND,
            hci.HCI_LE_CS_WRITE_CACHED_REMOTE_FAE_TABLE_COMMAND,
            hci.HCI_LE_CS_SET_CHANNEL_CLASSIFICATION_COMMAND,
            hci.HCI_LE_CS_SET_PROCEDURE_PARAMETERS_COMMAND,
            hci.HCI_LE_CS_TEST_COMMAND,
            hci.HCI_LE_CS_READ_LOCAL_SUPPORTED_CAPABILITIES_V2_COMMAND,
        )
        for opcode in sync_opcodes:
            harness.events.clear()
            harness.send(hci.HCI_Command(op_code=opcode))
            assert len(harness.events) == 1
            event = harness.events[0]
            assert isinstance(event, hci.HCI_Command_Complete_Event)
            assert event.command_opcode == opcode
            assert isinstance(event.return_parameters, hci.HCI_StatusReturnParameters)
            assert (
                event.return_parameters.status
                == hci.HCI_ErrorCode.UNKNOWN_HCI_COMMAND_ERROR
            )
    finally:
        harness.close()
