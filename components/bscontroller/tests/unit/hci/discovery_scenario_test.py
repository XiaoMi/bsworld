# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""HCI advertising, scanning and sync state seen by the Host (Core Vol 4, Part
E, 7.8.5-7.8.11, 7.8.53-7.8.71, 7.7.65).

On-air behaviour behind these commands is specified in linklayer/air/. Here the
matrix is the HCI contract: {command} x {current state} x {parameter validity},
the public record views, and how LL reports become Host events (masks,
duplicates, legacy vs extended report formats, fragmentation).
"""

from dataclasses import replace

import pytest

from bscontroller import hci
from bscontroller.config import ControllerConfig
from bscontroller.hci import HCI_LE_ADV_DATA_SIZE_MAX
from bscontroller.linklayer import LL_MAFS_US, LL_PERIODIC_INTERVAL_UNIT_US
from bscontroller.linklayer.advertising_event import (
    advertising_time_us,
    periodic_time_us,
)
from bscontroller.linklayer.advertising_pdu import ExtendedPdu
from bscontroller.linklayer.api import AdvertisingPayload
from bscontroller.linklayer.discovery import Advertising, PeriodicSync
from bscontroller.linklayer.state import (
    AdvertisingProperties,
    AdvertisingReport,
    DataStatus,
)
from bscontroller.radio.base import PHY_CODED_S2_FACTOR, PHY_CODED_S8_FACTOR, Phy
from tests.hci_commands import PEER_ADDRESS, create_sync, extended_parameters
from tests.unit.hci.harness import IUT_ADDRESS, PEERS, ErrorCode

Operation = hci.HCI_LE_Set_Extended_Advertising_Data_Command.Operation
Options = hci.HCI_LE_Periodic_Advertising_Create_Sync_Command.Options
Properties = (
    hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.AdvertisingProperties
)
LEGACY = AdvertisingProperties.LEGACY_ADVERTISING_PDU_USED
ESTABLISHED = hci.HCI_LE_Periodic_Advertising_Sync_Established_Event


def data(handle, operation, payload, field='advertising'):
    command = (
        hci.HCI_LE_Set_Extended_Advertising_Data_Command
        if field == 'advertising'
        else hci.HCI_LE_Set_Extended_Scan_Response_Data_Command
    )
    return command(handle, operation, 0, payload)


def periodic_data(handle, operation, payload):
    return hci.HCI_LE_Set_Periodic_Advertising_Data_Command(handle, operation, payload)


# ---------------------------------------------------------------------------
# Public advertising records (read-only views of LL state)
# ---------------------------------------------------------------------------
def test_extended_set_record_is_published_with_parameters(host):
    """An extended advertising set publishes a record carrying its parameters (Vol 4,
    Part E, 7.8.53).
    """
    command = extended_parameters(advertising_handle=3)
    host.cmd(command)
    record = host.controller.advertising_sets[3]
    assert record.parameters.advertising_handle == 3
    assert record.address == IUT_ADDRESS and record.random_address is None
    assert not record.enabled and record.data == b''


def test_extended_advertising_v2_codes_are_independent_and_v1_restores_defaults(host):
    """LE Coded choices belong to each advertising channel (Vol 4, E, 7.8.53)."""
    coded = dict(
        primary_advertising_phy=Phy.LE_CODED, secondary_advertising_phy=Phy.LE_CODED
    )
    host.cmd(extended_parameters(coding_options=(3, 4), **coded))
    item = host.link.advertisers[0]
    assert item.primary_coding.factor() == PHY_CODED_S2_FACTOR
    assert item.secondary_coding.factor() == PHY_CODED_S8_FACTOR
    host.cmd(extended_parameters(**coded))
    item = host.link.advertisers[0]
    assert (
        item.primary_coding.factor()
        == item.secondary_coding.factor()
        == PHY_CODED_S8_FACTOR
    )
    host.cmd(extended_parameters(coding_options=(0xFF, 0xFF)))
    assert host.link.advertisers[0].primary_phy == Phy.LE_1M
    host.cmd(
        extended_parameters(coding_options=(0xFF, 0), **coded),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    assert host.link.advertisers[0].primary_phy == Phy.LE_1M


@pytest.mark.parametrize(
    'option,status',
    [(1, ErrorCode.PACKET_TOO_LONG_ERROR), (3, ErrorCode.SUCCESS)],
)
def test_coded_advertising_data_budget_assumes_s8_unless_s2_is_required(
    host, option, status
):
    """The same S=2 transmission can have distinct Host capacity budgets (7.8.54)."""
    host.cmd(
        extended_parameters(
            primary_advertising_phy=Phy.LE_CODED,
            secondary_advertising_phy=Phy.LE_CODED,
            coding_options=(option, option),
        )
    )
    host.cmd(data(0, Operation.FIRST_FRAGMENT, bytes(200)))
    host.cmd(data(0, Operation.LAST_FRAGMENT, bytes(200)), status)


def test_record_views_follow_ll_payloads_and_are_immutable(host):
    """Verify the record exposes advertising, scan-response and periodic payloads from
    LL state as immutable snapshots, that re-sending parameters preserves stored
    payloads, and that later LL changes do not alter an earlier snapshot (Vol 4, Part E,
    7.8.53-7.8.62).
    """
    # Legacy PDUs through extended commands may carry both payload kinds.
    host.cmd(extended_parameters(advertising_event_properties=16))
    record = host.controller.advertising_sets[0]
    service = host.ll.advertising
    service.store_data(0, AdvertisingPayload.ADVERTISING, b'advertising data')
    service.store_data(0, AdvertisingPayload.SCAN_RESPONSE, b'scan response')
    service.store_data(0, AdvertisingPayload.PERIODIC, b'periodic data')
    snapshot = record.data
    assert isinstance(snapshot, bytes)
    with pytest.raises(AttributeError):
        record.data = b'bypass'
    # Re-sending parameters must not discard the published payloads.
    host.cmd(extended_parameters(advertising_event_properties=16))
    assert (
        record.data,
        record.scan_response_data,
        record.periodic_advertising_data,
    ) == (
        b'advertising data',
        b'scan response',
        b'periodic data',
    )
    service.store_data(0, AdvertisingPayload.ADVERTISING, b'new')
    assert record.data == b'new' and snapshot == b'advertising data'


def test_record_without_ll_state_uses_its_own_storage(host):
    """Verify ``AdvertisingSet`` and ``LegacyAdvertiser`` records constructed without
    live LL state expose the values they were created with.
    """
    from bscontroller.hci.records import AdvertisingSet, LegacyAdvertiser

    record = AdvertisingSet(
        host.controller,
        9,
        data=bytearray(b'd'),
        scan_response_data=bytearray(b's'),
        periodic_advertising_data=bytearray(b'p'),
        enabled=True,
        random_address=PEERS[0],
    )
    assert (
        record.data,
        record.scan_response_data,
        record.periodic_advertising_data,
    ) == (
        b'd',
        b's',
        b'p',
    )
    assert record.enabled and record.random_address == PEERS[0]
    assert record.address is None
    legacy = LegacyAdvertiser(
        host.controller, advertising_data=b'a', scan_response_data=b'r', enabled=True
    )
    assert (legacy.advertising_data, legacy.scan_response_data, legacy.enabled) == (
        b'a',
        b'r',
        True,
    )


def test_random_address_record_selection(host):
    """Verify Set Advertising Set Random Address is disallowed while a connectable set
    is enabled. Once disabled, the command updates the record. The advertising address
    depends on the own-address type (Vol 4, Part E, 7.8.52).
    """
    random = hci.Address('C0:12:34:56:78:9A')
    for handle, own in enumerate(
        (hci.OwnAddressType.PUBLIC, hci.OwnAddressType.RANDOM)
    ):
        host.cmd(
            extended_parameters(
                advertising_handle=handle,
                own_address_type=own,
                advertising_event_properties=Properties.CONNECTABLE_ADVERTISING,
            )
        )
        live = host.link.advertisers[handle]
        original = live.address
        command = hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(handle, random)
        live.enabled = True
        host.cmd(command, ErrorCode.COMMAND_DISALLOWED_ERROR)
        assert live.address == original and live.random_address is None
        live.enabled = False
        host.cmd(command)
        record = host.controller.advertising_sets[handle]
        assert record.random_address == random
        assert record.address == (
            random if own == hci.OwnAddressType.RANDOM else IUT_ADDRESS
        )
        assert live.address == (
            random if own == hci.OwnAddressType.RANDOM else original
        )
    host.cmd(
        hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(99, random),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )


@pytest.mark.parametrize(
    'own', [hci.OwnAddressType.PUBLIC, hci.OwnAddressType.RESOLVABLE_OR_PUBLIC]
)
def test_extended_advertising_uses_public_address_at_start(host, own):
    """An enabled set keeps its address until the next disable and start."""
    host.cmd(extended_parameters(own_address_type=own))
    enable = hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0])
    disable = hci.HCI_LE_Set_Extended_Advertising_Enable_Command(0, [0], [0], [0])
    record = host.controller.advertising_sets[0]
    first = hci.Address('F0:11:22:33:44:55/P')
    second = hci.Address('F0:11:22:33:44:66/P')

    def check_address(address):
        assert record.address == address
        offset = len(host.radio.sent)
        host.loop.run_until_complete(host.link.advance_to_us(host.radio.now_us + 1000))
        sent = [ExtendedPdu.decode(packet.pdu) for packet in host.radio.sent[offset:]]
        assert [pdu.address for pdu in sent if pdu.address is not None] == [
            bytes(address)
        ]

    host.ll.set_public_address(first)
    host.cmd(enable)
    check_address(first)
    host.ll.set_public_address(second)
    host.cmd(enable)
    check_address(first)
    host.cmd(disable)
    host.cmd(enable)
    check_address(second)


def test_legacy_record_address_selection(host):
    """A legacy advertiser uses the random address when the own type is random (Vol 4,
    Part E, 7.8.5, 7.8.4).
    """
    random = hci.Address('C0:00:00:00:00:07')
    host.cmd(hci.HCI_LE_Set_Random_Address_Command(random))
    host.cmd(
        hci.HCI_LE_Set_Advertising_Parameters_Command(
            32, 32, 0, 1, 0, IUT_ADDRESS, 7, 0
        )
    )
    assert host.controller.le_legacy_advertiser.address == random


def test_remove_and_clear_drop_records(host):
    """Remove and Clear Advertising Sets drop the matching records (Vol 4, Part E,
    7.8.59, 7.8.60).
    """
    host.cmd(extended_parameters(advertising_handle=0))
    host.cmd(extended_parameters(advertising_handle=1))
    host.cmd(hci.HCI_LE_Remove_Advertising_Set_Command(0))
    assert list(host.controller.advertising_sets) == [1]
    host.cmd(hci.HCI_LE_Clear_Advertising_Sets_Command())
    assert not host.controller.advertising_sets and not host.link.advertisers


def test_legacy_data_update_keeps_the_running_context(host):
    """Updating legacy advertising data keeps the running advertiser object (Vol 4, Part
    E, 7.8.7).
    """
    host.cmd(hci.HCI_LE_Set_Advertising_Enable_Command(1))
    executing = host.link.advertisers[-1]
    host.cmd(hci.HCI_LE_Set_Advertising_Data_Command(b'updated'))
    assert host.link.advertisers[-1] is executing
    assert executing.enabled and bytes(executing.data) == b'updated'


@pytest.mark.parametrize('enable', [2, 0xFF])
def test_legacy_enable_validation(host, enable):
    """Legacy advertising enable rejects out-of-range enable values (Vol 4, Part E,
    7.8.9).
    """
    host.cmd(
        hci.HCI_LE_Set_Advertising_Enable_Command(enable),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


# ---------------------------------------------------------------------------
# Advertising Tx power (7.8.6)
# ---------------------------------------------------------------------------
def test_read_advertising_power_is_listed_and_defaults_to_zero(host):
    """Read Advertising Physical Channel Tx Power is supported and defaults to 0 (Vol 4,
    Part E, 7.8.6).
    """
    mask = int.from_bytes(
        host.cmd(hci.HCI_Read_Local_Supported_Commands_Command()).supported_commands,
        'little',
    )
    assert (
        mask
        & hci.HCI_SUPPORTED_COMMANDS_MASKS[
            hci.HCI_LE_READ_ADVERTISING_PHYSICAL_CHANNEL_TX_POWER_COMMAND
        ]
    )
    result = host.cmd(hci.HCI_LE_Read_Advertising_Physical_Channel_Tx_Power_Command())
    assert result.wire == bytes.fromhex('040e050107200000')
    assert host.ll.advertising.snapshot(-1) is None  # A read creates no LL state.


@pytest.mark.parametrize(
    'power,compensation,reported',
    [(-127, 0, -127), (-20, -25, -22), (0, 50, 5), (20, 100, 20)],
)
def test_read_advertising_power_uses_signed_legacy_power(
    host, power, compensation, reported
):
    """The advertising Tx-power read reports signed radiative power (Vol 4, Part E,
    7.8.6 and 7.8.76).
    """
    host.cmd(hci.HCI_LE_Write_RF_Path_Compensation_Command(compensation, 0))
    commands = host.controller.le_procedures
    host.ll.advertising.configure_legacy(
        replace(commands.advertising._legacy_configuration(), tx_power_dbm=power)
    )
    result = host.cmd(hci.HCI_LE_Read_Advertising_Physical_Channel_Tx_Power_Command())
    assert result.tx_power_level == reported
    assert result.wire[-1:] == reported.to_bytes(1, 'little', signed=True)


# ---------------------------------------------------------------------------
# Extended advertising data assembly (7.8.54, 7.8.55, 7.8.62)
# ---------------------------------------------------------------------------
def test_fragments_publish_only_on_last(host):
    """Fragmented advertising data publishes only on the last fragment (Vol 4, Part E,
    7.8.54).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    record = host.controller.advertising_sets[0]
    host.cmd(data(0, Operation.FIRST_FRAGMENT, b'first'))
    assert record.data == b''
    host.cmd(data(0, Operation.LAST_FRAGMENT, b'last'))
    assert record.data == b'firstlast' == bytes(host.link.advertisers[0].data)
    assert not host.controller.le_procedures.advertising.fragments
    host.cmd(
        data(0, Operation.LAST_FRAGMENT, b'orphan'), ErrorCode.COMMAND_DISALLOWED_ERROR
    )


def test_interleaved_advertising_and_periodic_fragments_stay_separate(host):
    """Assemble each payload independently and reject a partial periodic train."""
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    host.cmd(data(0, Operation.FIRST_FRAGMENT, b'adv-'))
    host.cmd(periodic_data(0, Operation.FIRST_FRAGMENT, b'periodic-'))
    host.cmd(data(0, Operation.LAST_FRAGMENT, b'tail'))

    record = host.controller.advertising_sets[0]
    assert record.data == b'adv-tail'
    assert not record.periodic_advertising_data
    enable = hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0)
    host.cmd(enable, ErrorCode.COMMAND_DISALLOWED_ERROR)

    host.cmd(periodic_data(0, Operation.LAST_FRAGMENT, b'tail'))
    assert record.periodic_advertising_data == b'periodic-tail'
    host.cmd(enable)


def test_extended_enable_rejects_incomplete_advertising_or_scan_fragments(host):
    """Vol 4, Part E, 7.8.56: reject enabling sets with incomplete fragments."""
    host.cmd(extended_parameters(advertising_handle=0, advertising_event_properties=0))
    host.cmd(extended_parameters(advertising_handle=1, advertising_event_properties=0))
    host.cmd(
        extended_parameters(
            advertising_handle=2,
            advertising_event_properties=Properties.SCANNABLE_ADVERTISING,
        )
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    host.cmd(data(0, Operation.COMPLETE_DATA, b'ready'))
    host.cmd(data(1, Operation.FIRST_FRAGMENT, b'part1-'))
    host.cmd(data(2, Operation.FIRST_FRAGMENT, b'scan1-', field='scan'))

    # Single set with only FIRST_FRAGMENT fails and stays disabled.
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [1], [0], [0]),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    assert not host.controller.advertising_sets[1].enabled

    # Batch enable fails atomically in both handle orders.
    for order in ([0, 1], [1, 0]):
        host.cmd(
            hci.HCI_LE_Set_Extended_Advertising_Enable_Command(
                1, order, [0, 0], [0, 0]
            ),
            ErrorCode.COMMAND_DISALLOWED_ERROR,
        )
        assert not host.controller.advertising_sets[0].enabled
        assert not host.controller.advertising_sets[1].enabled

    # Incomplete scan response data also blocks enabling its set.
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [2], [0], [0]),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    assert not host.controller.advertising_sets[2].enabled

    # Unrelated incomplete handles and periodic fragments do not block set 0.
    host.cmd(periodic_data(0, Operation.FIRST_FRAGMENT, b'per-'))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))
    assert host.controller.advertising_sets[0].enabled
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(0, [0], [0], [0]))
    assert not host.controller.advertising_sets[0].enabled

    # Completing LAST_FRAGMENT allows enabling sets 1 and 2.
    host.cmd(data(1, Operation.LAST_FRAGMENT, b'part2'))
    host.cmd(data(2, Operation.LAST_FRAGMENT, b'scan2', field='scan'))
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [1, 2], [0, 0], [0, 0])
    )
    assert host.controller.advertising_sets[1].enabled
    assert host.controller.advertising_sets[2].enabled


def test_oversize_sequence_discards_all_data(host):
    """An oversize fragment sequence is rejected and discards all data (Vol 4, Part E,
    7.8.54).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(data(0, Operation.COMPLETE_DATA, b'old'))
    host.cmd(data(0, Operation.FIRST_FRAGMENT, bytes(251)))
    for _ in range(5):
        host.cmd(data(0, Operation.INTERMEDIATE_FRAGMENT, bytes(251)))
    host.cmd(
        data(0, Operation.LAST_FRAGMENT, bytes(251)),
        ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR,
    )
    assert host.controller.advertising_sets[0].data == b''
    host.cmd(data(0, Operation.LAST_FRAGMENT, b'x'), ErrorCode.COMMAND_DISALLOWED_ERROR)
    assert HCI_LE_ADV_DATA_SIZE_MAX < 7 * 251


def test_fragments_disallowed_while_enabled(host):
    """Fragmented data writes are disallowed while the set is enabled (Vol 4, Part E,
    7.8.54).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))
    host.cmd(
        data(0, Operation.FIRST_FRAGMENT, b'x'), ErrorCode.COMMAND_DISALLOWED_ERROR
    )
    host.cmd(data(0, Operation.COMPLETE_DATA, b'x'))


def test_periodic_fragments_depend_only_on_periodic_enable_state(host):
    """Vol 4, Part E, 7.8.62: periodic fragmentation checks periodic_enabled only."""
    host.cmd(extended_parameters(advertising_handle=0, advertising_event_properties=0))
    # Unconfigured periodic advertising still rejects periodic data writes.
    host.cmd(
        periodic_data(0, Operation.FIRST_FRAGMENT, b'a'),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )

    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))

    # Extended is enabled while periodic is disabled: full periodic fragment
    # assembly succeeds, while UNCHANGED_DATA on periodic is still invalid.
    host.cmd(periodic_data(0, Operation.FIRST_FRAGMENT, b'p1-'))
    host.cmd(periodic_data(0, Operation.INTERMEDIATE_FRAGMENT, b'p2-'))
    host.cmd(periodic_data(0, Operation.LAST_FRAGMENT, b'p3'))
    record = host.controller.advertising_sets[0]
    assert record.periodic_advertising_data == b'p1-p2-p3'
    host.cmd(
        periodic_data(0, Operation.UNCHANGED_DATA, b''),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )

    # Enable periodic and disable extended: periodic fragments are now
    # disallowed while COMPLETE/UNCHANGED succeed, and extended fragments work.
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(0, [0], [0], [0]))
    host.cmd(
        periodic_data(0, Operation.FIRST_FRAGMENT, b'x'),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    host.cmd(periodic_data(0, Operation.UNCHANGED_DATA, b''))
    host.cmd(periodic_data(0, Operation.COMPLETE_DATA, b'replaced'))
    assert record.periodic_advertising_data == b'replaced'

    host.cmd(data(0, Operation.FIRST_FRAGMENT, b'adv1-'))
    host.cmd(data(0, Operation.LAST_FRAGMENT, b'adv2'))
    assert record.data == b'adv1-adv2'


@pytest.mark.parametrize(
    'properties,field,status',
    [
        (
            Properties.SCANNABLE_ADVERTISING,
            'advertising',
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (0, 'scan', ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (
            Properties.USE_LEGACY_ADVERTISING_PDUS,
            'advertising-fragment',
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            Properties.USE_LEGACY_ADVERTISING_PDUS,
            'advertising-long',
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
    ],
    ids=['scannable-data', 'nonscannable-scan', 'legacy-fragment', 'legacy-long'],
)
def test_data_placement_rules(host, properties, field, status):
    """Data placement rules reject payloads incompatible with the set type (Vol 4, Part
    E, 7.8.54, 7.8.55).
    """
    host.cmd(extended_parameters(advertising_event_properties=properties))
    if field == 'advertising':
        command = data(0, Operation.COMPLETE_DATA, b'x')
    elif field == 'scan':
        command = data(0, Operation.COMPLETE_DATA, b'x', field='scan')
    elif field == 'advertising-fragment':
        command = data(0, Operation.FIRST_FRAGMENT, b'x')
    else:
        command = data(0, Operation.COMPLETE_DATA, bytes(32))
    host.cmd(command, status)


@pytest.mark.parametrize(
    'stored,properties,status',
    [
        (
            'scan',
            Properties.CONNECTABLE_ADVERTISING | Properties.DIRECTED_ADVERTISING,
            ErrorCode.SUCCESS,
        ),
        ('scan', 0, ErrorCode.SUCCESS),
        (
            'advertising',
            Properties.SCANNABLE_ADVERTISING,
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
    ],
    ids=['scan-to-directed', 'scan-to-nonscannable', 'data-to-scannable'],
)
def test_reconfigure_with_stored_payload(host, stored, properties, status):
    """Verify LE Set Extended Advertising Parameters returns Invalid HCI Command
    Parameters when the event type does not support advertising data and the set already
    contains some, and has no such error for scan response data left by an earlier
    scannable configuration (Vol 4, Part E, 7.8.53). Zephyr's Host re-uses a set this
    way after legacy scannable advertising.
    """
    first = Properties.SCANNABLE_ADVERTISING if stored == 'scan' else 0
    host.cmd(
        extended_parameters(
            advertising_event_properties=first,
            peer_address=PEER_ADDRESS,
        )
    )
    host.cmd(data(0, Operation.COMPLETE_DATA, b'x', field=stored))
    host.cmd(
        extended_parameters(
            advertising_event_properties=properties,
            peer_address=PEER_ADDRESS,
        ),
        status,
    )
    if stored == 'scan':
        assert host.controller.advertising_sets[0].scan_response_data == b'x'


def test_empty_fragment_is_invalid(host):
    """A first fragment with no data is invalid (Vol 4, Part E, 7.8.54)."""
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(
        data(0, Operation.FIRST_FRAGMENT, b''),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_unchanged_data_requires_enabled_set_with_data(host):
    """Verify the UNCHANGED_DATA operation (advance the DID without changing data) is
    valid only on an enabled set with existing data and an empty payload (Vol 4, Part E,
    7.8.54).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(
        data(0, Operation.UNCHANGED_DATA, b''),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(data(0, Operation.COMPLETE_DATA, b'd'))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))
    did = host.link.advertisers[0].did
    host.cmd(data(0, Operation.UNCHANGED_DATA, b''))
    assert host.link.advertisers[0].did != did
    host.cmd(
        data(0, Operation.UNCHANGED_DATA, b'x'),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_advertising_did_depends_on_controller_seed(host):
    """Check the initial and renewed advertising DID (Vol 6, Part B, 4.4.2.11)."""
    pairs = []
    for seed in (23, 91, 23):
        host.link.random.seed(seed)
        host.cmd(extended_parameters())
        item = host.link.advertisers[0]
        initial = item.did
        host.cmd(data(0, Operation.COMPLETE_DATA, b'd'))
        assert item.did != initial
        pairs.append((initial, item.did))
        host.cmd(hci.HCI_LE_Remove_Advertising_Set_Command(0))
    assert pairs[0] == pairs[2]
    assert all(first != second for first, second in zip(pairs[0], pairs[1]))


def test_scan_response_rejects_reserved_operation(host):
    """Operation 0x04 is reserved for scan responses (Vol 4, Part E, 7.8.55)."""
    host.cmd(
        extended_parameters(
            advertising_event_properties=Properties.SCANNABLE_ADVERTISING
        )
    )
    host.cmd(data(0, Operation.COMPLETE_DATA, b'rsp', field='scan'))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))
    item = host.link.advertisers[0]
    did = item.did
    host.cmd(
        data(0, Operation.UNCHANGED_DATA, b'', field='scan'),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    assert item.scan_response == b'rsp' and item.did == did


def test_periodic_unchanged_data_renews_only_the_periodic_did(host):
    """Verify that Operation 0x04 needs enabled periodic advertising, stored periodic
    data and an empty payload, and that it renews only the periodic DID, keeping the
    data and the advertising set's DID (Vol 4, Part E, 7.8.62; Vol 6, Part B, 4.4.2.11).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    host.cmd(periodic_data(0, Operation.COMPLETE_DATA, b'periodic'))
    host.cmd(
        periodic_data(0, Operation.UNCHANGED_DATA, b''),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    host.cmd(
        periodic_data(0, Operation.UNCHANGED_DATA, b'periodic'),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    item = host.link.advertisers[0]
    did, periodic_did = item.did, item.periodic_did
    host.cmd(periodic_data(0, Operation.UNCHANGED_DATA, b''))
    assert item.periodic_did != periodic_did and item.did == did
    assert bytes(item.periodic_data) == b'periodic'
    host.cmd(periodic_data(0, Operation.COMPLETE_DATA, b''))
    host.cmd(
        periodic_data(0, Operation.UNCHANGED_DATA, b''),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_advertising_and_periodic_data_have_separate_dids(host):
    """Each payload renews only its own DID (Vol 6, Part B, 4.4.2.11)."""
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    item = host.link.advertisers[0]
    for _ in range(2):
        did, periodic_did = item.did, item.periodic_did
        host.cmd(periodic_data(0, Operation.COMPLETE_DATA, b'same'))
        assert item.periodic_did != periodic_did and item.did == did
    periodic_did = item.periodic_did
    host.cmd(data(0, Operation.COMPLETE_DATA, b'advertising'))
    assert item.did != did and item.periodic_did == periodic_did


def test_periodic_did_is_random_and_never_repeats(host, monkeypatch):
    """Verify that the first periodic configuration draws the DID from all 4096 values,
    and that each renewal draws from the 4095 values other than the current DID, so 0
    and 0xFFF are both reachable (Vol 6, Part B, 4.4.2.11).
    """
    draws = iter([0, 0, 0xFFE, 0xFFE])
    ranges = []

    def randrange(stop):
        ranges.append(stop)
        return next(draws)

    host.cmd(extended_parameters(advertising_event_properties=0))
    monkeypatch.setattr(host.link.random, 'randrange', randrange)
    for _ in range(2):
        host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    item = host.link.advertisers[0]
    assert (item.periodic_did, ranges) == (0, [4096])
    dids = []
    for _ in range(3):
        host.cmd(periodic_data(0, Operation.COMPLETE_DATA, b'same'))
        dids.append(item.periodic_did)
    assert dids == [1, 0xFFF, 0xFFE]
    assert ranges == [4096, 4095, 4095, 4095]


def test_active_data_update_that_does_not_fit_discards_data(host):
    """An active data update that cannot fit the interval is rejected (Vol 4, Part E,
    7.8.54).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    item = host.link.advertisers[0]
    item.enabled, item.data = True, bytearray(b'old')
    item.primary_phy = item.secondary_phy = Phy.LE_CODED
    item.interval_us = item.interval_max_us = 20_000
    host.cmd(
        data(0, Operation.COMPLETE_DATA, bytes(250)), ErrorCode.PACKET_TOO_LONG_ERROR
    )
    assert not item.data and not host.controller.le_procedures.advertising.fragments


def test_enable_widens_interval_within_host_range(host):
    """Verify that enabling a Coded-PHY set with large data widens the advertising
    interval, within the host's min/max, to a value that fits the data and is a multiple
    of 625 us (Vol 4, Part E, 7.8.56).
    """
    host.cmd(
        extended_parameters(
            advertising_event_properties=0,
            primary_advertising_phy=Phy.LE_CODED,
            secondary_advertising_phy=Phy.LE_CODED,
            primary_advertising_interval_min=32,
            primary_advertising_interval_max=160,
        )
    )
    host.cmd(data(0, Operation.COMPLETE_DATA, bytes(250)))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))
    item = host.link.advertisers[0]
    assert 20_000 < advertising_time_us(item) <= item.interval_us <= 100_000
    assert item.interval_us % 625 == 0


@pytest.mark.parametrize('phy', list(Phy))
def test_periodic_maximum_data_fits_its_train(host, phy):
    """Verify that the maximum-size periodic advertising data can be assembled across
    fragments and enabled for each secondary PHY (Vol 4, Part E, 7.8.61, 7.8.62).
    """
    host.cmd(
        extended_parameters(
            advertising_event_properties=0, secondary_advertising_phy=phy
        )
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 400, 400, 0))
    for offset in range(0, HCI_LE_ADV_DATA_SIZE_MAX, 250):
        operation = (
            Operation.FIRST_FRAGMENT
            if offset == 0
            else Operation.LAST_FRAGMENT
            if offset + 250 >= HCI_LE_ADV_DATA_SIZE_MAX
            else Operation.INTERMEDIATE_FRAGMENT
        )
        host.cmd(
            periodic_data(
                0, operation, bytes(min(250, HCI_LE_ADV_DATA_SIZE_MAX - offset))
            )
        )
    assert (
        len(host.controller.advertising_sets[0].periodic_advertising_data)
        == HCI_LE_ADV_DATA_SIZE_MAX
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))


def test_periodic_enable_without_radio_time_is_disallowed(host):
    """Enabling periodic advertising with no room in the interval is disallowed (Vol 4,
    Part E, 7.8.61).
    """
    host.cmd(
        extended_parameters(
            advertising_event_properties=0, secondary_advertising_phy=Phy.LE_CODED
        )
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 6, 6, 0))
    host.cmd(data(0, Operation.COMPLETE_DATA, bytes(191)))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))
    host.cmd(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    assert not host.link.advertisers[0].periodic_enabled


def test_periodic_data_on_running_train_respects_combined_budget(host):
    """Periodic data on a running train respects the combined time budget (Vol 4, Part
    E, 7.8.62).
    """
    host.cmd(
        extended_parameters(
            advertising_event_properties=0, secondary_advertising_phy=Phy.LE_CODED
        )
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 6, 6, 0))
    host.cmd(periodic_data(0, Operation.COMPLETE_DATA, b'old'))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    host.cmd(
        periodic_data(0, Operation.COMPLETE_DATA, bytes(191)),
        ErrorCode.PACKET_TOO_LONG_ERROR,
    )
    assert not host.link.advertisers[0].periodic_data


def test_advertising_data_cannot_starve_running_periodic_train(host):
    """Advertising data cannot grow to starve a running periodic train (Vol 4, Part E,
    7.8.54, 7.8.61).
    """
    host.cmd(
        extended_parameters(
            advertising_event_properties=0,
            secondary_advertising_phy=Phy.LE_CODED,
            primary_advertising_interval_max=0x4000,
        )
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 8, 8, 0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    host.cmd(
        data(0, Operation.COMPLETE_DATA, bytes(200)), ErrorCode.COMMAND_DISALLOWED_ERROR
    )


def test_periodic_enable_requires_compatible_set(host):
    """Verify Set Periodic Advertising Enable needs periodic parameters first, forbids
    making a running periodic set connectable, rejects an unknown set and an Enable
    value with a reserved bit (Vol 4, Part E, 7.8.61, 7.8.53, 7.8.63).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    # Making the running periodic set connectable is invalid (7.8.53).
    host.cmd(
        extended_parameters(
            advertising_event_properties=Properties.CONNECTABLE_ADVERTISING
        ),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 2),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    host.cmd(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0b100, 0),
        ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
    )


def test_periodic_only_advertising_changes_coding_at_the_next_anchor(host):
    """A same-PHY coding change preserves the running train (Vol 4, E, 7.8.53)."""
    host.cmd(
        extended_parameters(
            secondary_advertising_phy=Phy.LE_CODED, coding_options=(0, 3)
        )
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    host.cmd(periodic_data(0, Operation.COMPLETE_DATA, b'periodic data'))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(3, 0))
    item = host.link.advertisers[0]
    assert item.periodic_enabled and not item.enabled
    host.loop.run_until_complete(host.link.advance_to_us(item.periodic_next_us))
    (first,) = host.radio.sent
    assert first.end_us - first.start_us == Phy.LE_CODED.airtime_us(
        len(first.pdu), PHY_CODED_S2_FACTOR
    )
    anchor = item.periodic_next_us
    identity = (item.periodic_aa, item.periodic_crc, item.periodic_did)

    host.cmd(
        extended_parameters(
            secondary_advertising_phy=Phy.LE_CODED, coding_options=(0, 4)
        )
    )

    assert host.link.advertisers[0] is item
    assert (item.periodic_aa, item.periodic_crc, item.periodic_did) == identity
    assert (item.periodic_next_us, item.periodic_counter, item.periodic_adi) == (
        anchor,
        1,
        True,
    )
    host.loop.run_until_complete(host.link.advance_to_us(anchor))
    _, second = host.radio.sent
    assert second.pdu == first.pdu and second.access_address == first.access_address
    assert (
        second.start_us == anchor == first.start_us + 80 * LL_PERIODIC_INTERVAL_UNIT_US
    )
    assert second.end_us - second.start_us == Phy.LE_CODED.airtime_us(
        len(second.pdu), PHY_CODED_S8_FACTOR
    )


@pytest.mark.parametrize(
    'enable_extended,changes,status',
    [
        (
            False,
            {'secondary_advertising_phy': Phy.LE_1M},
            ErrorCode.COMMAND_DISALLOWED_ERROR,
        ),
        (
            False,
            {'advertising_event_properties': Properties.CONNECTABLE_ADVERTISING},
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (True, {}, ErrorCode.COMMAND_DISALLOWED_ERROR),
    ],
    ids=['different-secondary-phy', 'connectable', 'extended-enabled'],
)
def test_periodic_coding_reconfiguration_retains_core_restrictions(
    host, enable_extended, changes, status
):
    """Admit compatible reconfiguration only (Vol 4, Part E, 7.8.53)."""
    coded = {'secondary_advertising_phy': Phy.LE_CODED}
    command = extended_parameters(coding_options=(0, 3), **coded)
    host.cmd(command)
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    if enable_extended:
        host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]))

    host.cmd(extended_parameters(coding_options=(0, 4), **(coded | changes)), status)

    assert host.controller.advertising_sets[0].parameters == command


def test_periodic_only_coding_change_respects_the_live_interval(host):
    """Reject an S=8 request if the active S=2 train would overrun its interval."""
    coded = {'secondary_advertising_phy': Phy.LE_CODED}
    host.cmd(extended_parameters(coding_options=(0, 3), **coded))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 6, 6, 0))
    payload = bytes(160)
    host.cmd(periodic_data(0, Operation.COMPLETE_DATA, payload))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    item = host.link.advertisers[0]
    anchor = item.periodic_next_us

    host.cmd(
        extended_parameters(coding_options=(0, 4), **coded),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )

    assert host.link.advertisers[0] is item
    assert (item.periodic_next_us, item.periodic_interval) == (anchor, 6)
    assert item.periodic_data == payload
    assert item.secondary_coding.factor() == PHY_CODED_S2_FACTOR


def test_pawr_coding_change_keeps_data_before_the_reserved_response_slots(host):
    """Avoid publishing a coding that pushes queued PAwR data past its slots."""
    coded = {'secondary_advertising_phy': Phy.LE_CODED}
    host.cmd(extended_parameters(coding_options=(0, 3), **coded))
    host.cmd(
        hci.HCI_LE_Set_Periodic_Advertising_Parameters_V2_Command(
            0, 80, 80, 0, 2, 16, 2, 10, 2
        )
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    host.in_loop(host.link.roles.advertising.update)
    item = host.link.advertisers[0]
    assert item.pawr_state is not None
    payload = bytes(90)
    host.cmd(
        hci.HCI_LE_Set_Periodic_Advertising_Subevent_Data_Command(
            0, [0], [0], [1], [payload]
        )
    )

    host.cmd(
        extended_parameters(coding_options=(0, 4), **coded),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )

    assert host.link.advertisers[0] is item
    assert item.pawr_state.data[0].data == payload
    assert item.secondary_coding.factor() == PHY_CODED_S2_FACTOR


def test_periodic_enable_includes_adi_on_request(host):
    """Enable bit 1 selects the ADI field; disabling ignores it (Vol 4, Part
    E, 7.8.63).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0))
    item = host.link.advertisers[0]
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0b11, 0))
    assert item.periodic_enabled and item.periodic_adi
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0b01, 0))
    assert item.periodic_enabled and not item.periodic_adi
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0b10, 0))
    assert not item.periodic_enabled and not item.periodic_adi


def test_periodic_enable_counts_adi_airtime(host):
    """Verify that the two ADI octets in AUX_SYNC_IND and each AUX_CHAIN_IND count
    toward the periodic interval budget, so data that fits without the ADI can be too
    long with it (Vol 4, Part E, 7.8.63; Vol 6, Part B, 2.3.1.7, 2.3.1.8).
    """
    host.cmd(extended_parameters(advertising_event_properties=0))
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 6, 6, 0))
    item = host.link.advertisers[0]
    budget = 6 * LL_PERIODIC_INTERVAL_UNIT_US - LL_MAFS_US

    def fits(length, adi):
        candidate = replace(item, periodic_data=bytes(length), periodic_adi=adi)
        return periodic_time_us(candidate) < budget

    length = max(n for n in range(1, 1000) if fits(n, False))
    assert not fits(length, True)
    for offset in range(0, length, 250):
        chunk = bytes(min(250, length - offset))
        operation = (
            Operation.FIRST_FRAGMENT
            if not offset
            else Operation.LAST_FRAGMENT
            if offset + 250 >= length
            else Operation.INTERMEDIATE_FRAGMENT
        )
        host.cmd(periodic_data(0, operation, chunk))
    assert len(item.periodic_data) == length
    host.cmd(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0b11, 0),
        ErrorCode.PACKET_TOO_LONG_ERROR,
    )
    assert not item.periodic_enabled


# ---------------------------------------------------------------------------
# Extended advertising enable and capacity (7.8.56-7.8.60)
# ---------------------------------------------------------------------------
def test_set_capacity_and_atomic_enable(host):
    """Verify the supported-set count matches capacity, configuring one set beyond it
    fails, and an extended enable naming an unknown set fails atomically (no set
    enabled) while a valid multi-set enable enables all named sets (Vol 4, Part E,
    7.8.56, 7.8.58).
    """
    count = host.cmd(
        hci.HCI_LE_Read_Number_Of_Supported_Advertising_Sets_Command()
    ).num_supported_advertising_sets
    assert count == ControllerConfig().advertising_set_count
    for handle in range(count):
        host.cmd(extended_parameters(advertising_handle=handle))
    host.cmd(
        extended_parameters(advertising_handle=count),
        ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR,
    )
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0, 254], [0, 0], [0, 0]),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    assert not any(s.enabled for s in host.controller.advertising_sets.values())
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0, 1], [0, 0], [0, 0])
    )
    assert all(host.link.advertisers[handle].enabled for handle in (0, 1))


def test_enable_with_mismatched_arrays_or_empty_enable(host):
    """Extended enable rejects mismatched arrays and an empty enable list (Vol 4, Part
    E, 7.8.56).
    """
    host.cmd(extended_parameters())
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [], [], []),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(2, [0], [0], [0]),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_enable_rejects_data_that_cannot_fit_interval(host):
    """Enabling rejects data too large to fit the advertising interval (Vol 4, Part E,
    7.8.56).
    """
    host.cmd(
        extended_parameters(
            advertising_event_properties=0,
            primary_advertising_phy=Phy.LE_CODED,
            secondary_advertising_phy=Phy.LE_CODED,
        )
    )
    host.link.advertisers[0].data = bytearray(1600)
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]),
        ErrorCode.PACKET_TOO_LONG_ERROR,
    )


@pytest.mark.parametrize('duration', [0, 1, 128, 129])
def test_high_duty_duration_validates_all_sets(host, duration):
    """Check high-duty Duration in 10-ms units (Vol 4, Part E, 7.8.56)."""
    host.cmd(extended_parameters(advertising_handle=1))
    properties = (
        Properties.USE_LEGACY_ADVERTISING_PDUS
        | Properties.CONNECTABLE_ADVERTISING
        | Properties.DIRECTED_ADVERTISING
        | Properties.HIGH_DUTY_CYCLE_DIRECTED_CONNECTABLE_ADVERTISING
    )
    host.cmd(
        extended_parameters(
            advertising_event_properties=properties, peer_address=PEERS[0]
        )
    )
    valid = 1 <= duration <= 128
    host.cmd(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(
            1, [1, 0], [0, duration], [0, 0]
        ),
        ErrorCode.SUCCESS if valid else ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    assert all(item.enabled == valid for item in host.link.advertisers.values())
    assert host.link.advertisers[0].deadline_us == (
        duration * 10_000 if valid else None
    )


@pytest.mark.parametrize(
    'changes,status',
    [
        (
            dict(own_address_type=4),
            ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
        ),
        (
            dict(advertising_filter_policy=4),
            ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
        ),
        (
            dict(secondary_advertising_phy=4),
            ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
        ),
        (dict(advertising_tx_power=50), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (
            dict(scan_request_notification_enable=2),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            dict(advertising_event_properties=1 << 10),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            dict(
                advertising_event_properties=Properties.USE_LEGACY_ADVERTISING_PDUS
                | Properties.DIRECTED_ADVERTISING
            ),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            dict(
                advertising_event_properties=Properties.USE_LEGACY_ADVERTISING_PDUS,
                primary_advertising_phy=Phy.LE_CODED,
            ),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            dict(
                advertising_event_properties=Properties.HIGH_DUTY_CYCLE_DIRECTED_CONNECTABLE_ADVERTISING
            ),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
        (
            dict(
                advertising_event_properties=Properties.ANONYMOUS_ADVERTISING
                | Properties.SCANNABLE_ADVERTISING
            ),
            ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
        ),
    ],
)
def test_extended_parameter_validation(host, changes, status):
    """Extended advertising parameter validation rejects invalid combinations (Vol 4,
    Part E, 7.8.53).
    """
    host.cmd(extended_parameters(**changes), status)
    assert not host.controller.advertising_sets


@pytest.mark.parametrize('compensation,transceiver', [(0, -8), (50, -13)])
def test_tx_power_selection_is_returned(host, compensation, transceiver):
    """Set Extended Parameters reports the selected radiative Tx power (Vol 4, Part E,
    7.8.53 and 7.8.76).
    """
    host.cmd(hci.HCI_LE_Write_RF_Path_Compensation_Command(compensation, 0))
    result = host.cmd(extended_parameters(advertising_tx_power=-8))
    assert result.selected_tx_power == -8
    assert host.ll.advertising.snapshot(0).tx_power_dbm == transceiver


def test_tx_power_selection_rejects_unattainable_maximum(host):
    """An unattainable power limit prevents creation of an advertising set."""
    host.cmd(hci.HCI_LE_Write_RF_Path_Compensation_Command(50, 0))
    host.cmd(
        extended_parameters(advertising_tx_power=-127),
        ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
    )
    assert host.ll.advertising.snapshot(0) is None


# ---------------------------------------------------------------------------
# Advertising reports to the Host (7.7.65.2, 7.7.65.13)
# ---------------------------------------------------------------------------
def report(host, data=b'data', properties=LEGACY, status=DataStatus.COMPLETE, **kw):
    host.notify(
        'on_advertisement',
        kw.pop('address', PEER_ADDRESS),
        data,
        kw.pop('rssi', -45.4),
        AdvertisingReport(
            properties,
            status,
            primary_coding=kw.pop('primary_coding', 0),
            secondary_coding=kw.pop('secondary_coding', 0),
        ),
        kw.pop('sid', None),
        kw.pop('interval', 0),
        kw.pop('tx_power', None),
        **kw,
    )


def enable_scan(host, extended=False, duplicates=0):
    if extended:
        host.cmd(
            hci.HCI_LE_Set_Extended_Scan_Parameters_Command(0, 0, 1, [0], [16], [16])
        )
        host.cmd(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, duplicates, 0, 0))
    else:
        host.cmd(hci.HCI_LE_Set_Scan_Parameters_Command(0, 16, 16, 0, 0))
        host.cmd(hci.HCI_LE_Set_Scan_Enable_Command(1, duplicates))


def test_reports_are_dropped_while_not_scanning(host):
    """Advertising reports are dropped when scanning is not enabled (Vol 4, Part E,
    7.7.65.2).
    """
    report(host)
    host.ut_rx_q_is_empty()


def test_extended_report_applies_rx_path_compensation(host):
    """RF receive path compensation affects the reported RSSI."""
    host.cmd(hci.HCI_LE_Write_RF_Path_Compensation_Command(0, -50))
    enable_scan(host, extended=True)
    report(host, rssi=-45, tx_power=-3)
    (entry,) = host.ut_rx(hci.HCI_LE_Extended_Advertising_Report_Event).reports
    assert (entry.rssi, entry.tx_power) == (-40, -3)


@pytest.mark.parametrize('support,expected', [(False, 0x03), (True, 0x04)])
def test_coded_report_exposes_s2_only_with_host_support(host, support, expected):
    """Advertising report PHY values depend on Host bit 41 (7.7.65.13)."""
    host.cmd(hci.HCI_LE_Set_Host_Feature_Command(41, support))
    enable_scan(host, extended=True)
    report(
        host,
        properties=AdvertisingProperties(0),
        primary_coding=PHY_CODED_S2_FACTOR,
        secondary_coding=PHY_CODED_S8_FACTOR,
        primary_phy=Phy.LE_CODED,
        secondary_phy=Phy.LE_CODED,
    )
    (entry,) = host.ut_rx(hci.HCI_LE_Extended_Advertising_Report_Event).reports
    assert (entry.primary_phy, entry.secondary_phy) == (expected, 0x03)


@pytest.mark.parametrize(
    'properties,expected',
    [
        (
            LEGACY
            | AdvertisingProperties.CONNECTABLE_ADVERTISING
            | AdvertisingProperties.SCANNABLE_ADVERTISING,
            0,
        ),
        (
            LEGACY
            | AdvertisingProperties.CONNECTABLE_ADVERTISING
            | AdvertisingProperties.DIRECTED_ADVERTISING,
            1,
        ),
        (LEGACY | AdvertisingProperties.SCANNABLE_ADVERTISING, 2),
        (LEGACY, 3),
        (
            LEGACY
            | AdvertisingProperties.SCANNABLE_ADVERTISING
            | AdvertisingProperties.SCAN_RESPONSE,
            4,
        ),
    ],
)
def test_legacy_report_event_types(host, properties, expected):
    """Legacy advertising reports encode the spec's event-type values (Vol 4, Part E,
    7.7.65.2).
    """
    enable_scan(host)
    report(host, properties=properties)
    event = host.ut_rx(hci.HCI_LE_Advertising_Report_Event)
    (entry,) = event.reports
    assert (entry.event_type, entry.address, entry.data, entry.rssi) == (
        expected,
        PEER_ADDRESS,
        b'data',
        -45,
    )


def test_legacy_scan_cannot_report_extended_pdus(host):
    """Legacy scanning does not report extended advertising PDUs (Vol 4, Part E,
    7.7.65.2).
    """
    enable_scan(host)
    report(host, properties=AdvertisingProperties(0))
    host.ut_rx_q_is_empty()


def test_extended_report_fields_and_fragmentation(host):
    """Verify extended scanning reports a long truncated advertisement across fragments
    with the right data-status bits, SID, interval, Tx power, PHYs, direct address and
    clamped RSSI (Vol 4, Part E, 7.7.65.13).
    """
    enable_scan(host, extended=True)
    payload = bytes(range(250)) * 2
    report(
        host,
        payload,
        AdvertisingProperties.CONNECTABLE_ADVERTISING,
        DataStatus.TRUNCATED,
        sid=5,
        interval=80,
        tx_power=-3,
        target=IUT_ADDRESS,
        primary_phy=Phy.LE_CODED,
        secondary_phy=Phy.LE_2M,
        rssi=-500,
    )
    events = [
        host.ut_rx(hci.HCI_LE_Extended_Advertising_Report_Event) for _ in range(3)
    ]
    entries = [event.reports[0] for event in events]
    assert b''.join(entry.data for entry in entries) == payload
    assert [(entry.event_type >> 5) & 3 for entry in entries] == [1, 1, 2]
    first = entries[0]
    assert (
        first.advertising_sid,
        first.periodic_advertising_interval,
        first.tx_power,
    ) == (5, 80, -3)
    assert (first.primary_phy, first.secondary_phy) == (Phy.LE_CODED, Phy.LE_2M)
    assert first.direct_address == IUT_ADDRESS and first.rssi == -127
    host.ut_rx_q_is_empty()


def test_extended_report_of_legacy_pdu_has_no_secondary_phy(host):
    """An extended report of a legacy PDU omits the secondary PHY and SID (Vol 4, Part
    E, 7.7.65.13).
    """
    enable_scan(host, extended=True)
    report(host, b'', LEGACY, secondary_phy=Phy.LE_2M)
    (entry,) = host.ut_rx(hci.HCI_LE_Extended_Advertising_Report_Event).reports
    assert entry.secondary_phy == 0 and entry.advertising_sid == 0xFF
    assert entry.tx_power == 0x7F and entry.data == b''


@pytest.mark.parametrize('extended', [False, True])
def test_duplicate_filter_without_adi_ignores_payload_changes(host, extended):
    """A device retains one advertising record even as its payload changes.

    Core Vol 6, Part B, 4.4.3.5 identifies reports without ADI by address
    and processes advertising and scan-response reports separately.
    """
    enable_scan(host, extended=extended, duplicates=1)
    for index in range(1024):
        report(host, index.to_bytes(2, 'little'))
    report(host, b'first response', LEGACY | AdvertisingProperties.SCAN_RESPONSE)
    report(host, b'new response', LEGACY | AdvertisingProperties.SCAN_RESPONSE)

    assert [event.reports[0].data for event in host.events] == [
        bytes(2),
        b'first response',
    ]
    assert len(host.controller.le_procedures.scan_events.duplicate_filter._reports) == 2


def test_duplicate_filter_without_adi_allows_longer_partial_report(host):
    """In extended scanning, a longer prefix and the complete report may follow."""
    enable_scan(host, extended=True, duplicates=1)
    properties = AdvertisingProperties(0)
    report(host, b'a', properties, DataStatus.TRUNCATED)
    report(host, b'b', properties, DataStatus.TRUNCATED)
    report(host, b'abc', properties, DataStatus.TRUNCATED)
    report(host, b'abcd', properties)
    report(host, b'abcde', properties, DataStatus.TRUNCATED)
    assert [event.reports[0].data for event in host.events] == [b'a', b'abc', b'abcd']


@pytest.mark.parametrize('extended', [False, True])
def test_duplicate_history_evicts_the_least_recent_report(configured, extended):
    """A per-Controller limit bounds history and a recently seen entry stays."""
    config = ControllerConfig.from_mapping(
        {
            'defaults': {'maxScanDuplicateEntries': 4},
            'controllers': {'iut': {'max_scan_duplicate_entries': 2}},
        },
        'iut',
    )
    host = configured(config)
    enable_scan(host, extended=extended, duplicates=1)
    a, b, c = PEERS[:3]
    for address in (a, b, a, c, a, b):
        report(host, address=address)
    assert [event.reports[0].address for event in host.events] == [a, b, c, b]
    assert len(host.controller.le_procedures.scan_events.duplicate_filter._reports) == 2


def test_duplicate_history_resets_when_scanning_restarts(host):
    """Duplicate history clears when scanning is disabled and re-enabled (Vol 4, Part E,
    7.8.11).
    """
    enable_scan(host, duplicates=1)
    report(host)
    host.cmd(hci.HCI_LE_Set_Scan_Enable_Command(0, 0))
    host.cmd(hci.HCI_LE_Set_Scan_Enable_Command(1, 1))
    report(host)
    assert len(host.events) == 2


def test_duplicate_history_resets_each_period_only_when_asked(host):
    """Per-period duplicate reset happens only with the reset-each-period option (Vol 4,
    Part E, 7.8.64).
    """
    host.cmd(hci.HCI_LE_Set_Extended_Scan_Parameters_Command(0, 0, 1, [0], [16], [16]))
    host.cmd(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 2, 1, 1))
    report(host)
    host.notify('on_scan_period')
    report(host)
    assert len(host.events) == 2
    host.events.clear()
    host.cmd(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 1, 1, 1))
    report(host)
    host.notify('on_scan_period')
    report(host)
    assert len(host.events) == 1


@pytest.mark.parametrize(
    'mask', [hci.HCI_Set_Event_Mask_Command, hci.HCI_LE_Set_Event_Mask_Command]
)
@pytest.mark.parametrize(
    'event',
    [
        hci.HCI_LE_Advertising_Report_Event,
        hci.HCI_LE_Directed_Advertising_Report_Event,
        hci.HCI_LE_Extended_Advertising_Report_Event,
    ],
)
def test_masked_report_is_not_counted_as_seen(host, mask, event):
    """Verify that when the advertising-report event is masked, a dropped report is not
    remembered, so it is not later filtered as a duplicate (Vol 4, Part E, 7.3.1,
    7.8.10).
    """
    extended = event is hci.HCI_LE_Extended_Advertising_Report_Event
    enable_scan(host, extended=extended, duplicates=1)
    properties = 0 if extended else LEGACY
    target = None
    if event is hci.HCI_LE_Directed_Advertising_Report_Event:
        properties |= (
            AdvertisingProperties.DIRECTED_ADVERTISING
            | AdvertisingProperties.CONNECTABLE_ADVERTISING
        )
        target = hci.Address(
            bytes.fromhex('112233445566'), hci.AddressType.UNABLE_TO_RESOLVE
        )
    bit = (
        hci.HCI_LE_META_EVENT
        if mask is hci.HCI_Set_Event_Mask_Command
        else event.subevent_code
    )
    mask_without_report = ((1 << 64) - 1) ^ (1 << (bit - 1))
    host.cmd(mask(mask_without_report.to_bytes(8, 'little')))
    report(host, b'', properties, target=target)
    host.ut_rx_q_is_empty()
    host.cmd(mask(b'\xff' * 8))
    host.ut_rx_q_is_empty()
    report(host, b'', properties, target=target)
    host.ut_rx(event)
    report(host, b'', properties, target=target)
    host.ut_rx_q_is_empty()


def test_scan_request_received_event(host):
    """A scan request from a peer raises a Scan Request Received event (Vol 4, Part E,
    7.7.65.19).
    """
    host.cmd(extended_parameters(advertising_handle=2))
    host.notify('on_scan_request', host.link.advertisers[2], PEERS[1])
    host.ut_rx(
        hci.HCI_LE_Scan_Request_Received_Event,
        advertising_handle=2,
        scanner_address=PEERS[1],
    )


@pytest.mark.parametrize('legacy', [False, True])
def test_advertising_ended_event_format(host, legacy):
    """Verify that advertising ending on timeout is reported as an Enhanced Connection
    Complete (status timeout) for a legacy directed advertiser and as an Advertising Set
    Terminated event for an extended set, with the completed-event count clamped (Vol 4,
    Part E, 7.7.65.18, 7.7.65).
    """
    if legacy:
        host.cmd(
            hci.HCI_LE_Set_Advertising_Parameters_Command(
                0, 0, 1, 0, PEERS[0].address_type, PEERS[0], 7, 0
            )
        )
        host.cmd(hci.HCI_LE_Set_Advertising_Enable_Command(1))
        item = host.link.advertisers[-1]
    else:
        host.cmd(extended_parameters(advertising_handle=4))
        item = host.link.advertisers[4]
        item.events = 300
    host.notify(
        'on_advertising_ended',
        item,
        ErrorCode.ADVERTISING_TIMEOUT_ERROR,
    )
    if legacy:
        host.ut_rx(
            hci.HCI_LE_Enhanced_Connection_Complete_Event,
            status=ErrorCode.ADVERTISING_TIMEOUT_ERROR,
            peer_address=PEERS[0],
        )
    else:
        host.ut_rx(
            hci.HCI_LE_Advertising_Set_Terminated_Event,
            status=ErrorCode.ADVERTISING_TIMEOUT_ERROR,
            advertising_handle=4,
            num_completed_extended_advertising_events=255,
        )


def test_masked_advertising_completion_still_updates_records(host):
    """A masked advertising completion still updates the Controller records (Vol 4, Part
    E, 7.3.1, 7.8.56).
    """
    host.cmd(hci.HCI_Set_Event_Mask_Command(bytes(8)))
    host.cmd(extended_parameters(advertising_event_properties=16))
    host.cmd(hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [1]))
    assert host.controller.advertising_sets[0].enabled
    host.loop.run_until_complete(host.link.advance_to_us(2000))
    host._drain()
    assert not host.controller.advertising_sets[0].enabled
    assert host.radio.sent and not host.events


# ---------------------------------------------------------------------------
# Scan configuration and Filter Accept List state (7.8.10-7.8.17)
# ---------------------------------------------------------------------------
def test_scan_configuration_is_detached(host):
    """The scan-parameters view exposed over HCI is frozen and detached (Vol 4, Part E,
    7.8.10).
    """
    host.ll.discovery.enable_scanning(True)
    view = host.ll.discovery.scan_parameters
    from dataclasses import FrozenInstanceError

    with pytest.raises(FrozenInstanceError):
        view.start_us = 1
    assert host.ll.discovery.scan_parameters.backoff.count == 1


def test_filter_list_locked_while_any_role_uses_it(host):
    """The Filter Accept List is locked while an advertiser uses it (Vol 4, Part E,
    7.8.16).
    """
    host.cmd(
        hci.HCI_LE_Set_Advertising_Parameters_Command(32, 32, 0, 0, 0, PEERS[0], 7, 3)
    )
    host.cmd(hci.HCI_LE_Set_Advertising_Enable_Command(1))
    for command in (
        hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(0, PEERS[0]),
        hci.HCI_LE_Remove_Device_From_Filter_Accept_List_Command(0, PEERS[0]),
        hci.HCI_LE_Clear_Filter_Accept_List_Command(),
    ):
        host.cmd(command, ErrorCode.COMMAND_DISALLOWED_ERROR)


def test_filter_list_locked_while_initiating_with_policy(host):
    """The Filter Accept List is locked while initiating with a filter policy (Vol 4,
    Part E, 7.8.16).
    """
    from tests.hci_commands import create_connection

    host.cmd_status(create_connection(initiator_filter_policy=1))
    host.cmd(
        hci.HCI_LE_Add_Device_To_Filter_Accept_List_Command(0, PEERS[0]),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )


def test_filter_list_copies_address_keys(host):
    """The Filter Accept List stores a copied address key (Vol 4, Part E, 7.8.16)."""
    supplied = hci.Address('C0:12:34:56:78:9A')
    expected = hci.Address(bytes(supplied), supplied.address_type)
    host.ll.discovery.edit_filter(supplied, True, 8)
    supplied.address_bytes = bytes(6)
    assert expected in host.link.accept_list


# ---------------------------------------------------------------------------
# Periodic synchronization state (7.8.67-7.8.71, 7.8.88)
# ---------------------------------------------------------------------------
Add = hci.HCI_LE_Add_Device_To_Periodic_Advertiser_List_Command
Remove = hci.HCI_LE_Remove_Device_From_Periodic_Advertiser_List_Command
Clear = hci.HCI_LE_Clear_Periodic_Advertiser_List_Command


def test_periodic_list_capacity_errors_and_reset(host):
    """Verify the Periodic Advertiser List rejects duplicates and over-capacity adds,
    validates address type, supports remove/add, and is cleared by Reset (Vol 4, Part E,
    7.8.70, 7.8.71, 7.8.72).
    """
    capacity = host.cmd(
        hci.HCI_LE_Read_Periodic_Advertiser_List_Size_Command()
    ).periodic_advertiser_list_size
    addresses = [
        hci.Address((0x123456789A00 + index).to_bytes(6, 'little'), 0)
        for index in range(capacity + 1)
    ]
    for address in addresses[:-1]:
        host.cmd(Add(0, address, 0))
    host.cmd(Add(0, addresses[0], 0), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR)
    host.cmd(Add(0, addresses[-1], 0), ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR)
    host.cmd(Remove(0, addresses[0], 0))
    host.cmd(Add(0, addresses[-1], 0))
    host.cmd(
        Add(hci.AddressType.PUBLIC_IDENTITY, PEER_ADDRESS, 0),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(
        Add(PEER_ADDRESS.address_type, PEER_ADDRESS, 16),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(hci.HCI_Reset_Command())
    host.cmd(
        Remove(0, addresses[-1], 0), ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR
    )


@pytest.mark.parametrize('use_list', [False, True])
def test_periodic_list_locked_during_pending_sync(host, use_list):
    """Verify Periodic Advertiser List edits are refused while a Create Sync is pending
    (whether or not it uses the list), and succeed again after the sync is cancelled
    (Vol 4, Part E, 7.8.70, 7.8.67, 7.8.68).
    """
    host.cmd(Add(PEER_ADDRESS.address_type, PEER_ADDRESS, 3))
    host.cmd_status(
        create_sync(
            options=int(Options.USE_PERIODIC_ADVERTISER_LIST) if use_list else 0
        )
    )
    for command in (
        Add(PEER_ADDRESS.address_type, PEER_ADDRESS, 4),
        Remove(PEER_ADDRESS.address_type, PEER_ADDRESS, 3),
        Clear(),
    ):
        host.cmd(command, ErrorCode.COMMAND_DISALLOWED_ERROR)
    host.cmd(hci.HCI_LE_Periodic_Advertising_Create_Sync_Cancel_Command())
    host.ut_rx(ESTABLISHED, status=ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR)
    host.cmd(Clear())


def test_sync_capacity_handles_and_reset(host):
    """Verify Create Sync rejects an already-synced SID and an over-capacity request,
    reuses a handle freed by Terminate Sync, reports the cancelled SID with handle 0,
    and clears all syncs on Reset (Vol 4, Part E, 7.8.67, 7.8.69).
    """
    # SID 8 stays free: the table holds one sync per SID 0-7, then other peers.
    for index in range(ControllerConfig().max_periodic_syncs):
        address = PEER_ADDRESS if index < 8 else PEERS[index]
        host.link.syncs[index + 1] = PeriodicSync(
            address, index % 8, 100_000, 100_000, established=True, handle=index + 1
        )
    host.cmd_status(
        create_sync(advertising_sid=3), ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR
    )
    host.cmd_status(
        create_sync(advertising_sid=8), ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR
    )
    host.cmd(hci.HCI_LE_Periodic_Advertising_Terminate_Sync_Command(4))
    host.cmd_status(create_sync(advertising_sid=8))
    assert host.link.sync.handle == 4
    host.cmd(hci.HCI_LE_Periodic_Advertising_Create_Sync_Cancel_Command())
    cancelled = host.ut_rx(
        ESTABLISHED, status=ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR
    )
    assert cancelled.sync_handle == 0 and cancelled.advertising_sid == 8
    host.cmd(hci.HCI_Reset_Command())
    assert not host.link.syncs and host.link.sync is None


def test_sync_events_content(host):
    """Verify the periodic sync lifecycle events report correct handle, SID, address,
    PHY, interval and clock accuracy; fragmented reports with clamped RSSI/Tx power; and
    sync loss (Vol 4, Part E, 7.7.65.14-7.7.65.16).
    """
    from bscontroller.linklayer.advertising_pdu import SyncInfo

    sync = PeriodicSync(
        PEER_ADDRESS,
        2,
        100_000,
        0,
        handle=3,
        phy=Phy.LE_2M,
        info=SyncInfo(0, 80, (1 << 37) - 1, 1, 1, 0, sca=5),
    )
    host.notify('on_sync_established', sync, 0)
    host.ut_rx(
        ESTABLISHED,
        status=0,
        sync_handle=3,
        advertising_sid=2,
        advertiser_address=PEER_ADDRESS,
        advertiser_phy=Phy.LE_2M,
        periodic_advertising_interval=80,
        advertiser_clock_accuracy=5,
    )
    host.notify(
        'on_periodic_report', sync, bytes(300), -200.0, None, DataStatus.TRUNCATED
    )
    first = host.ut_rx(
        hci.HCI_LE_Periodic_Advertising_Report_Event,
        data_status=1,
        rssi=-127,
        tx_power=127,
    )
    last = host.ut_rx(hci.HCI_LE_Periodic_Advertising_Report_Event, data_status=2)
    assert len(first.data) + len(last.data) == 300
    host.notify('on_sync_lost', sync)
    host.ut_rx(hci.HCI_LE_Periodic_Advertising_Sync_Lost_Event, sync_handle=3)


def test_failed_sync_reports_handle_zero(host):
    """A failed sync establishment reports handle 0 and zero interval (Vol 4, Part E,
    7.7.65.14).
    """
    sync = PeriodicSync(PEER_ADDRESS, 2, 100_000, handle=3)
    host.notify(
        'on_sync_established', sync, ErrorCode.CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR
    )
    host.ut_rx(ESTABLISHED, sync_handle=0, periodic_advertising_interval=0)


def test_create_sync_option_and_cte_validation(host):
    """Create Sync validates the CTE type and advertiser address type (Vol 4, Part E,
    7.8.67).
    """
    host.cmd_status(
        create_sync(sync_cte_type=1),
        ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
    )
    host.cmd_status(
        create_sync(advertiser_address_type=hci.AddressType.PUBLIC_IDENTITY),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_receive_enable_changes_reporting(host):
    """Set Periodic Advertising Receive Enable toggles report delivery (Vol 4, Part E,
    7.8.88).
    """
    host.link.syncs[1] = PeriodicSync(
        PEER_ADDRESS, 1, 100_000, 0, established=True, handle=1
    )
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(1, 0))
    assert not host.link.syncs[1].reports_enabled
    host.cmd(hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(1, 1))
    assert host.link.syncs[1].reports_enabled


def test_extended_advertising_record_parameters_follow_reconfigure(host):
    """An advertising-set record reflects a reconfigured SID (Vol 4, Part E, 7.8.53)."""
    host.cmd(extended_parameters(advertising_sid=1))
    host.cmd(extended_parameters(advertising_sid=2))
    assert host.controller.advertising_sets[0].parameters.advertising_sid == 2
    assert isinstance(host.link.advertisers[0], Advertising)


# ---------------------------------------------------------------------------
# Monitoring Advertisers list commands (Vol 4, Part E, 7.8.146-7.8.150)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'address_type,low,high,timeout',
    [
        (2, -70, -40, 1),
        (0, -128, -40, 1),
        (0, 21, 21, 1),
        (0, -70, 21, 1),
        (0, -40, -70, 1),
        (0, -70, -40, 0),
    ],
)
def test_monitoring_invalid_add_parameters(host, address_type, low, high, timeout):
    """Reject invalid address, RSSI, threshold ordering and timeout parameters."""
    host.cmd(
        hci.HCI_LE_Add_Device_To_Monitored_Advertisers_List_Command(
            address_type, PEER_ADDRESS, low, high, timeout
        ),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_monitoring_list_capacity_duplicate_and_remove(host):
    """Exercise list capacity, duplicate insertion and invalid removals across H4."""
    capacity = host.cmd(
        hci.HCI_LE_Read_Monitored_Advertisers_List_Size_Command()
    ).number
    for index in range(capacity):
        address = hci.Address(
            index.to_bytes(6, 'little'), hci.AddressType.PUBLIC_DEVICE
        )
        host.cmd(
            hci.HCI_LE_Add_Device_To_Monitored_Advertisers_List_Command(
                0, address, -70, -40, 1
            )
        )
    host.cmd(
        hci.HCI_LE_Add_Device_To_Monitored_Advertisers_List_Command(
            0, address, -70, -40, 1
        )
    )
    host.cmd(
        hci.HCI_LE_Add_Device_To_Monitored_Advertisers_List_Command(
            0, PEER_ADDRESS, -70, -40, 1
        ),
        ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR,
    )
    host.cmd(
        hci.HCI_LE_Remove_Device_From_Monitored_Advertisers_List_Command(2, address),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(hci.HCI_LE_Clear_Monitored_Advertisers_List_Command())
    host.cmd(
        hci.HCI_LE_Remove_Device_From_Monitored_Advertisers_List_Command(0, address),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
    host.cmd(
        hci.HCI_LE_Enable_Monitoring_Advertisers_Command(2),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )
