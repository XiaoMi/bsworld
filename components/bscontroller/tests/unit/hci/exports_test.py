# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Public API export boundary checks for bscontroller.hci."""

from __future__ import annotations

from bscontroller import hci
from bscontroller.hci import packets
from tests.unit.hci.harness import HciHarness


def test_hci_exports_public_packet_types_and_helpers():
    modules = (
        packets.codec,
        packets.commands,
        packets.constants,
        packets.data,
        packets.events,
    )
    names = [name for module in modules for name in module.__all__]
    assert len(names) == len(set(names))
    assert set(packets.__all__) == {
        *names,
        'Address',
        'AddressType',
        'OwnAddressType',
        'InvalidPacketError',
        'Role',
    }
    assert set(hci.__all__) == {
        *packets.__all__,
        'H4Parser',
        'LeFeature',
        'LeFeatureMask',
    }
    for module in modules:
        for name in module.__all__:
            assert getattr(hci, name) is getattr(module, name)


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
