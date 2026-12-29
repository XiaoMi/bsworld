# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Periodic Advertising Sync Transfer (Core Vol 6, Part B, 2.4.2.27, 5.1.13;
Vol 4, Part E, 7.8.89-7.8.92).

Matrix: sender {local set, synchronized train} x {SyncInfo timing, field
encoding, waiting for a describable train, dropping an ended one,
retransmission, HCI errors}; recipient {transfer mode, PHY validity,
connEventCount in the past/future, counter limits, duplicate train, address
resolution, length, feature, capacity, CTE_Type}. Scenarios drive the LLCP
harness (llcp/harness.py); the first-AUX_SYNC_IND outcome is covered on the
air in air/sync_transfer_test.py.
"""

import struct

import pytest

from bscontroller.address import Address, AddressType
from bscontroller.linklayer import (
    LL_CONN_INTERVAL_UNIT_US,
    LL_DATA_CHANNEL_MAP_ALL,
    LL_EVENT_COUNTER_MASK,
    LL_PERIODIC_INTERVAL_UNIT_US,
    LL_RESPONSE_TIMEOUT_US,
)
from bscontroller.linklayer.advertising_pdu import SyncInfo
from bscontroller.linklayer.discovery import PeriodicSync
from bscontroller.linklayer.features import LeFeatureMask
from bscontroller.linklayer.privacy import address_hash
from bscontroller.radio.base import Phy
from tests.hci_commands import extended_parameters
from tests.unit.linklayer.llcp.harness import (
    CENTRAL,
    PERIPHERAL,
    ROLES,
    ErrorCode,
    Opcode,
    hci,
    unknown_rsp,
)
from tests.unit.linklayer.periodic import (
    ADVERTISER,
    CTRDATA,
    PERIODIC_INTERVAL,
    SERVICE_DATA,
    SYNC_AA,
    SYNC_CRC,
    indication,
    sync_info,
)

RECIPIENT = LeFeatureMask.PERIODIC_ADVERTISING_SYNC_TRANSFER_RECIPIENT
RECEIVED = hci.HCI_LE_Periodic_Advertising_Sync_Transfer_Received_Event
PERIODIC_US = PERIODIC_INTERVAL * LL_PERIODIC_INTERVAL_UNIT_US
CONNECTION_US = 24 * LL_CONN_INTERVAL_UNIT_US
IDENTITY = Address('C0:AA:BB:CC:DD:EE', AddressType.RANDOM_DEVICE)
PEER_IRK = bytes(range(1, 17))
OFFSET_UNIT_300 = 1 << 13
OFFSET_ADJUST = 1 << 14
OFFSET_ADJUST_US = 2_457_600


def rpa(key, prand=bytes.fromhex('456789')[::-1]):
    return Address(address_hash(key, prand) + prand, AddressType.RANDOM_DEVICE)


def decode(payload):
    """Decode the PDU independently and resolve its SyncInfo reference point."""
    assert payload[0] == Opcode.LL_PERIODIC_SYNC_IND and len(payload) == 35
    identifier, info, event, last, flags, phy, address, sync_event = CTRDATA.unpack(
        payload[1:]
    )
    offset, interval, channels, aa, crc, counter = struct.unpack('<HH5sI3sH', info)
    unit = 300 if offset & OFFSET_UNIT_300 else 30
    delay = (offset & 0x1FFF) * unit + (
        OFFSET_ADJUST_US if offset & OFFSET_ADJUST else 0
    )
    return {
        'id': identifier,
        'event': event,
        'last': last,
        'sid': flags & 0x0F,
        'atype': flags >> 4 & 1,
        'sca': flags >> 5,
        'phy': phy,
        'address': address,
        'sync_event': sync_event,
        'delay': delay,
        'unit': unit,
        'interval': interval,
        'channels': int.from_bytes(channels, 'little'),
        'aa': aa,
        'crc': int.from_bytes(crc, 'little'),
        'counter': counter,
    }


def anchor_of(dut, fields):
    """Tnominal of the described AUX_SYNC_IND on the IUT's connection grid."""
    distance = (fields['event'] - dut.event_counter) & LL_EVENT_COUNTER_MASK
    if distance & 0x8000:
        distance -= LL_EVENT_COUNTER_MASK + 1
    return dut.connection.anchor_us + distance * CONNECTION_US + fields['delay']


def command(dut, packet):
    """Send an HCI command; pop and return its Command Complete parameters."""
    (event,) = dut.hci(packet)
    assert isinstance(event, hci.HCI_Command_Complete_Event)
    dut.controller.events.remove(event)
    return event.return_parameters


def command_status(dut, packet):
    return command(dut, packet).status


def periodic_set(dut, interval=PERIODIC_INTERVAL, *, enable=True):
    assert command_status(dut, extended_parameters()) == ErrorCode.SUCCESS
    parameters = hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(
        0, interval, interval, 0
    )
    assert command_status(dut, parameters) == ErrorCode.SUCCESS
    if enable:
        enable_command = hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0)
        assert command_status(dut, enable_command) == ErrorCode.SUCCESS
    return dut.link.advertisers[0]


def transmitted(dut, item):
    """The train transmits its scheduled AUX_SYNC_IND, as periodic_transmit does."""
    item.periodic_last_counter = item.periodic_counter
    dut.link.roles.advertising.periodic_completed(item)


def set_info_transfer(dut, handle=None, advertising_handle=0):
    return command_status(
        dut,
        hci.HCI_LE_Periodic_Advertising_Set_Info_Transfer_Command(
            dut.handle if handle is None else handle, SERVICE_DATA, advertising_handle
        ),
    )


def sync_transfer(dut, handle=None, sync_handle=1):
    return command(
        dut,
        hci.HCI_LE_Periodic_Advertising_Sync_Transfer_Command(
            dut.handle if handle is None else handle, SERVICE_DATA, sync_handle
        ),
    )


def synchronized(dut, *, last_rx_us, counter=7, address=ADVERTISER, phy=Phy.LE_1M):
    sync = PeriodicSync(
        address,
        2,
        10_000_000,
        10**12,
        info=SyncInfo(0, PERIODIC_INTERVAL, 0x1F00FF, SYNC_AA, SYNC_CRC, 0, sca=2),
        established=True,
        handle=1,
        last_rx_us=last_rx_us,
        last_counter=counter,
        phy=phy,
        advertiser_address=address,
    )
    dut.link.syncs[1] = sync
    return sync


def transfer_parameters(dut, mode=2, skip=0, timeout=100, cte=0, handle=None):
    return command(
        dut,
        hci.HCI_LE_Set_Periodic_Advertising_Sync_Transfer_Parameters_Command(
            dut.handle if handle is None else handle, mode, skip, timeout, cte
        ),
    )


def default_parameters(dut, mode=2, skip=0, timeout=100, cte=0):
    return command(
        dut,
        hci.HCI_LE_Set_Default_Periodic_Advertising_Sync_Transfer_Parameters_Command(
            mode, skip, timeout, cte
        ),
    )


def receive_mode(dut, mode=2, skip=0, timeout=100):
    return transfer_parameters(dut, mode, skip, timeout).status


def deliver(dut, payload):
    """The peer sends the PDU; the IUT acknowledges it and replies nothing."""
    dut.event_prepare()
    dut.lt_tx(payload)
    dut.lt_rx_q_is_empty()
    dut.event_done()


def transfers(dut):
    return dut.link.roles.synchronization.transfers


# ---------------------------------------------------------------------------
# Sender: local advertising set
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('local_sca', [0, 5])
def test_set_info_transfer_waits_for_the_first_aux_sync_ind(iut, role, local_sca):
    """Verify that the Advertising IUT holds LL_PERIODIC_SYNC_IND until its new train
    has transmitted an AUX_SYNC_IND, which lastPaEventCounter must name, then sends the
    Host Service_Data, its SID, address type, address, SCA, PHY bit and a SyncInfo that,
    relative to connEventCount, points at the next scheduled event within one offset
    unit (Vol 6, Part B, 2.4.2.27; Vol 4, Part E, 7.8.90). Runs for both roles.
    """
    dut = iut(role)
    dut.link.sleep_clock_accuracy = local_sca
    item = periodic_set(dut)
    dut.set_peer_features(RECIPIENT)
    assert set_info_transfer(dut) == ErrorCode.SUCCESS
    assert dut.connection.llcp.response_deadline_us is None
    first_us = item.periodic_next_us
    while dut.connection.anchor_us <= first_us:
        dut.run_events(1)
    transmitted(dut, item)
    dut.event_prepare()
    fields = decode(dut.lt_rx(Opcode.LL_PERIODIC_SYNC_IND))
    dut.tx_ack()
    assert fields['event'] == dut.event_counter
    target = anchor_of(dut, fields)
    dut.event_done()
    assert target <= item.periodic_next_us < target + fields['unit']
    assert (fields['last'], fields['counter']) == (0, 1) == (0, item.periodic_counter)
    assert (fields['id'], fields['sid'], fields['atype']) == (SERVICE_DATA, 3, 0)
    assert (fields['sca'], fields['phy']) == (local_sca, 0x01)
    assert fields['address'] == bytes(dut.controller.public_address)
    assert (fields['aa'], fields['crc']) == (item.periodic_aa, item.periodic_crc)
    assert fields['interval'] == PERIODIC_INTERVAL
    assert fields['channels'] & LL_DATA_CHANNEL_MAP_ALL == LL_DATA_CHANNEL_MAP_ALL
    dut.ut_rx_q_is_empty()
    assert not dut.connection.llcp.local_procedure_busy


@pytest.mark.parametrize('order', ['disable', 'disable-enable'])
def test_set_info_transfer_dropped_when_the_train_ends(central, order):
    """Verify that disabling the set's periodic advertising before its first
    AUX_SYNC_IND discards the waiting LL_PERIODIC_SYNC_IND, also when the Host enables a
    new train before the next connection event, and that a later transfer is not held
    behind it (Vol 6, Part B, 2.4.2.27; Vol 4, Part E, 7.8.90).
    """
    item = periodic_set(central)
    central.set_peer_features(RECIPIENT)
    assert set_info_transfer(central) == ErrorCode.SUCCESS
    toggle = hci.HCI_LE_Set_Periodic_Advertising_Enable_Command
    assert command_status(central, toggle(0, 0)) == ErrorCode.SUCCESS
    if order == 'disable-enable':
        assert command_status(central, toggle(1, 0)) == ErrorCode.SUCCESS
    central.run_events(1)
    assert not central.connection.llcp.has_pending('past')
    if order == 'disable':
        assert command_status(central, toggle(1, 0)) == ErrorCode.SUCCESS
    transmitted(central, item)
    assert set_info_transfer(central) == ErrorCode.SUCCESS
    central.event_prepare()
    fields = decode(central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND))
    assert fields['aa'] == item.periodic_aa
    central.tx_ack()
    central.event_done()
    central.run_events(1)
    assert (
        not central.connection.llcp.has_pending('past')
        and central.controls.active_transfer is None
    )


def test_set_info_transfer_names_last_transmitted_event(central):
    """lastPaEventCounter names an AUX_SYNC_IND the advertiser transmitted (Vol 6, Part
    B, 2.4.2.27).
    """
    item = periodic_set(central)
    item.periodic_counter, item.periodic_last_counter = 5, 4
    central.set_peer_features(RECIPIENT)
    assert set_info_transfer(central) == ErrorCode.SUCCESS
    central.event_prepare()
    fields = decode(central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND))
    assert (fields['last'], fields['counter']) == (4, 5)


def test_transfer_owns_the_acl_until_first_transmission(central):
    """Run T_PRT only while the sync indication is queued (Core 6.B.5.1.13, 5.2)."""
    item = periodic_set(central)
    central.set_peer_features(RECIPIENT)
    assert set_info_transfer(central) == ErrorCode.SUCCESS
    assert central.connection.llcp.next_deadline_us is None
    transmitted(central, item)
    central.event_prepare()
    deadline = central.radio.now_us + LL_RESPONSE_TIMEOUT_US
    assert central.connection.llcp.next_deadline_us == deadline
    central.host_start('read_remote_version')
    packet = central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND)
    assert central.connection.llcp.next_deadline_us is None
    central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND, packet)
    central.tx_ack()
    central.event_prepare()
    central.lt_rx(Opcode.LL_VERSION_IND)


def test_long_offset_moves_conn_event_count(central):
    """A train event beyond the largest offset moves connEventCount forward (Vol 6, Part
    B, 2.4.2.27, 2.3.4.6).
    """
    item = periodic_set(central, 4000)
    item.periodic_counter, item.periodic_last_counter = 1, 0
    central.set_peer_features(RECIPIENT)
    assert set_info_transfer(central) == ErrorCode.SUCCESS
    central.event_prepare()
    fields = decode(central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND))
    distance = (fields['event'] - central.event_counter) & LL_EVENT_COUNTER_MASK
    assert 0 < distance < 1 << 14
    assert fields['delay'] < CONNECTION_US
    target = anchor_of(central, fields)
    assert target <= item.periodic_next_us < target + fields['unit']


@pytest.mark.parametrize('role', ROLES)
def test_sync_conn_event_count_names_an_earlier_reception(iut, role):
    """Verify that the sender names the latest event with a received packet, and an
    earlier one once this event has received, so that it never equals the transmitting
    event (Vol 6, Part B, 2.4.2.27). Runs for both roles.
    """
    dut = iut(role)
    transmitted(dut, periodic_set(dut))
    dut.set_peer_features(RECIPIENT)
    connection = dut.connection
    for _ in range(3):
        dut.run_events(1)
    for _ in range(2):
        connection.received_in_event()
        dut.run_events(1)
    dut.run_events(1)
    assert connection.event_counter == 6 and connection.sync_event_counter == 4
    connection.received_in_event()
    assert set_info_transfer(dut) == ErrorCode.SUCCESS
    dut.event_prepare()
    assert decode(dut.lt_rx(Opcode.LL_PERIODIC_SYNC_IND))['sync_event'] == 4


def test_sync_conn_event_count_without_an_earlier_reception(peripheral):
    """With only this event received, syncConnEventCount names this event (Vol 6, Part
    B, 2.4.2.27).
    """
    connection = peripheral.connection
    peripheral.run_events(2)
    connection.received_in_event()
    assert connection.event_counter == connection.sync_event_counter == 2


def test_retransmission_keeps_the_prepared_pdu(central):
    """Verify that the fields are fixed at first transmission, so an unacknowledged PDU
    is retransmitted unchanged in a later event; its connEventCount still lies within
    2^14 events of that event (2.4.2.27).
    """
    transmitted(central, periodic_set(central))
    central.set_peer_features(RECIPIENT)
    assert set_info_transfer(central) == ErrorCode.SUCCESS
    central.event_prepare()
    first = central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND)
    central.event_done()
    central.event_prepare()
    assert central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND) == first
    central.tx_ack()


@pytest.mark.parametrize(
    'features,handle,advertising,enable,status',
    [
        (RECIPIENT, None, 1, True, ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR),
        (RECIPIENT, None, 0, False, ErrorCode.COMMAND_DISALLOWED_ERROR),
        (RECIPIENT, 0x0EFF, 0, True, ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR),
        (None, None, 0, True, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR),
        (0, None, 0, True, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR),
    ],
    ids=[
        'unknown-set',
        'periodic-disabled',
        'unknown-connection',
        'no-features',
        'no-recipient',
    ],
)
def test_set_info_transfer_errors(
    central, features, handle, advertising, enable, status
):
    """Set Info Transfer rejects an unusable set, connection or peer (Vol 4, Part E,
    7.8.90; Vol 6, Part B, 4.5.11).
    """
    periodic_set(central, enable=enable)
    central.set_peer_features(features)
    assert set_info_transfer(central, handle, advertising) == status
    central.event_prepare()
    central.lt_rx_q_is_empty()
    assert not central.connection.llcp.has_pending('past')


# ---------------------------------------------------------------------------
# Sender: synchronized train
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('role', ROLES)
def test_sync_transfer_describes_received_train(iut, role):
    """Verify that a synchronized IUT names the last received event in
    lastPaEventCounter, points SyncInfo at the following event, keeps the advertiser's
    SCA, channel map and PHY, and sends the over-air RPA with a random AType (Vol 6,
    Part B, 2.4.2.27; Vol 4, Part E, 7.8.89).
    """
    dut = iut(role)
    dut.run_events(10)
    address = rpa(PEER_IRK)
    synchronized(
        dut,
        last_rx_us=dut.connection.anchor_us - 30_000,
        address=address,
        phy=Phy.LE_2M,
    )
    dut.set_peer_features(RECIPIENT)
    assert sync_transfer(dut).status == ErrorCode.SUCCESS
    dut.event_prepare()
    payload = dut.lt_rx(Opcode.LL_PERIODIC_SYNC_IND)
    fields = decode(payload)
    assert fields['event'] == dut.event_counter
    target = anchor_of(dut, fields)
    assert target <= dut.connection.anchor_us + 70_000 < target + fields['unit']
    assert (fields['last'], fields['counter']) == (7, 8)
    info = SyncInfo.decode(payload[3:21])
    assert info.sca == 2 and info.channel_map == 0x1F00FF
    assert (fields['sca'], fields['phy'], fields['atype'], fields['sid']) == (
        5,
        0x02,
        1,
        2,
    )
    assert fields['address'] == bytes(address)


def test_counter_rule_falls_back_to_the_next_received_event(central):
    """An old reception makes SyncInfo name the event after it (Vol 6, Part B,
    2.4.2.27).
    """
    central.run_events(300)
    last = central.connection.anchor_us - 6_000_000
    synchronized(central, last_rx_us=last)
    central.set_peer_features(RECIPIENT)
    assert sync_transfer(central).status == ErrorCode.SUCCESS
    central.event_prepare()
    fields = decode(central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND))
    assert (fields['last'], fields['counter']) == (7, 8)
    target = anchor_of(central, fields)
    assert target <= last + PERIODIC_US < target + fields['unit']
    assert (central.event_counter - fields['event']) & LL_EVENT_COUNTER_MASK < 1 << 14
    assert fields['event'] != central.event_counter


def test_old_reception_waits_for_a_fresh_one(central):
    """A train last received 2^14 connection events ago waits for a reception (Vol 6,
    Part B, 2.4.2.27).
    """
    anchor = central.connection.anchor_us
    sync = synchronized(
        central, last_rx_us=anchor - (1 << 14) * CONNECTION_US - PERIODIC_US
    )
    central.set_peer_features(RECIPIENT)
    assert sync_transfer(central).status == ErrorCode.SUCCESS
    central.run_events(1)
    sync.last_rx_us, sync.last_counter = central.connection.anchor_us - 30_000, 9
    central.event_prepare()
    fields = decode(central.lt_rx(Opcode.LL_PERIODIC_SYNC_IND))
    assert (fields['last'], fields['counter']) == (9, 10)
    assert fields['event'] == central.event_counter


def test_sync_transfer_unknown_sync(central):
    """Sync Transfer for an unknown Sync_Handle is rejected (Vol 4, Part E, 7.8.89)."""
    central.set_peer_features(RECIPIENT)
    result = sync_transfer(central, 0x0EFF)
    assert result.status == ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR
    assert result.connection_handle == 0x0EFF


# ---------------------------------------------------------------------------
# Recipient
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('role', ROLES)
def test_default_mode_ignores_transfer(iut, role):
    """Verify that with Mode 0x00, the default after reset, a valid PDU is acknowledged
    without LL_UNKNOWN_RSP, synchronization or a Host event (Vol 4, Part E, 7.8.92; Vol
    6, Part B, 5.1.13). Runs for both roles.
    """
    dut = iut(role)
    deliver(dut, indication(event=dut.event_counter))
    assert not transfers(dut)
    dut.ut_rx_q_is_empty()


@pytest.mark.parametrize('phy', [0x00, 0x06, 0x07, 0x08, 0x80], ids=hex)
def test_unusable_phy_is_ignored(peripheral, phy):
    """A PHY field without exactly one supported bit is ignored (Vol 6, Part
    B, 5.1.13).
    """
    assert receive_mode(peripheral) == ErrorCode.SUCCESS
    deliver(peripheral, indication(event=peripheral.event_counter, phy=phy))
    assert not transfers(peripheral)
    peripheral.ut_rx_q_is_empty()


@pytest.mark.parametrize(
    'bit,phy', [(0x01, Phy.LE_1M), (0x02, Phy.LE_2M), (0x04, Phy.LE_CODED)]
)
@pytest.mark.parametrize('role', ROLES)
def test_transfer_starts_synchronizing(iut, role, bit, phy):
    """Verify that with receipt enabled the recipient starts a transfer synchronization
    on the indicated PHY at Tnominal = anchor(connEventCount) + offset, keeping SID,
    address, Service_Data and the mode's reporting, skip and timeout (Vol 6, Part B,
    5.1.13, 5.1.13.1; Vol 4, Part E, 7.8.91).
    """
    dut = iut(role)
    assert receive_mode(dut, mode=3, skip=2, timeout=100) == ErrorCode.SUCCESS
    anchor = dut.connection.anchor_us
    counter = dut.event_counter
    deliver(
        dut,
        indication(info=sync_info(100, counter=9), event=counter + 3, phy=bit, sid=4),
    )
    (sync,) = transfers(dut).values()
    assert not dut.link.syncs
    assert sync.next_us == anchor + 3 * CONNECTION_US + 3000
    assert sync.counter == 9 and sync.phy == phy
    assert (sync.address, sync.sid) == (ADVERTISER, 4)
    assert sync.transfer.connection_handle == dut.handle
    assert sync.transfer.service_data == SERVICE_DATA
    assert sync.reports_enabled and sync.filter_duplicates
    assert (sync.skip, sync.timeout_us) == (2, 1_000_000)
    dut.ut_rx_q_is_empty()


def test_past_reference_listens_for_the_next_event(central):
    """Verify that a connEventCount in the past is the nearest event with that counter,
    and that the recipient listens first for the train's next event after the PDU,
    advancing paEventCounter accordingly (Vol 6, Part B, 2.4.2.27, 5.1.13.1).
    """
    assert receive_mode(central) == ErrorCode.SUCCESS
    central.run_events(20)
    central.radio.now_us = central.connection.anchor_us + 500
    reference = central.connection.anchor_us - 10 * CONNECTION_US + 3000
    deliver(
        central,
        indication(
            info=sync_info(100, interval=6, counter=0xFFFE),
            event=(central.event_counter - 10) & LL_EVENT_COUNTER_MASK,
        ),
    )
    (sync,) = transfers(central).values()
    events, remainder = divmod(sync.next_us - reference, 7500)
    assert remainder == 0 and events > 0
    assert sync.next_us > central.radio.now_us >= sync.next_us - 7500
    assert sync.counter == (0xFFFE + events) & LL_EVENT_COUNTER_MASK


@pytest.mark.parametrize(
    'event,last,accepted',
    [
        (0x3FFF, 9, True),
        (-0x3FFF, 9, True),
        (0x4000, 9, False),
        (-0x4000, 9, False),
        (0, 10, True),
        (0, 9 + 50, True),
        (0, 9 + 51, False),
        (0, 9 - 51, False),
    ],
    ids=[
        'event-ahead-limit',
        'event-behind-limit',
        'event-ahead',
        'event-behind',
        'last-adjacent',
        'last-5s',
        'last-after-5s',
        'last-before-5s',
    ],
)
def test_counters_beyond_their_limits_are_ignored(central, event, last, accepted):
    """Counters outside the LL_PERIODIC_SYNC_IND limits are ignored (Vol 6, Part B,
    2.4.2.27).
    """
    assert receive_mode(central) == ErrorCode.SUCCESS
    deliver(
        central,
        indication(
            info=sync_info(100, counter=9),
            event=(central.event_counter + event) & LL_EVENT_COUNTER_MASK,
            last=last & LL_EVENT_COUNTER_MASK,
        ),
    )
    assert len(transfers(central)) == int(accepted)
    central.ut_rx_q_is_empty()


def test_already_synchronized_train_is_ignored(central):
    """A transfer for a synchronized train is ignored (Vol 6, Part B, 5.1.13; Vol 4,
    Part E, 7.7.65.24 Note).
    """
    assert receive_mode(central) == ErrorCode.SUCCESS
    synchronized(central, last_rx_us=0)
    deliver(central, indication(event=central.event_counter, sid=2))
    assert not transfers(central)
    deliver(central, indication(event=central.event_counter, sid=3))
    assert len(transfers(central)) == 1
    central.ut_rx_q_is_empty()


def test_transfer_in_progress_is_not_restarted(central):
    """A second transfer for a train being synchronized is ignored (Vol 6, Part B,
    5.1.13).
    """
    assert receive_mode(central) == ErrorCode.SUCCESS
    deliver(central, indication(event=central.event_counter))
    (first,) = transfers(central).values()
    deliver(central, indication(event=central.event_counter))
    assert list(transfers(central).values()) == [first]


def test_resolvable_advertiser_reports_identity(central):
    """A resolvable AdvA is resolved to the identity in the resolving list (Vol 6, Part
    B, 2.4.2.27; Vol 4, Part E, 7.7.65.24).
    """
    privacy = central.link.privacy
    assert privacy.add(IDENTITY, PEER_IRK, bytes(16)) == ErrorCode.SUCCESS
    assert privacy.set_enabled(True) == ErrorCode.SUCCESS
    assert receive_mode(central) == ErrorCode.SUCCESS
    address = rpa(PEER_IRK)
    deliver(
        central, indication(event=central.event_counter, random=True, address=address)
    )
    (sync,) = transfers(central).values()
    assert sync.address == Address(bytes(IDENTITY), AddressType.RANDOM_IDENTITY)
    assert sync.address.address_type == AddressType.RANDOM_IDENTITY
    assert sync.advertiser_address == address


@pytest.mark.parametrize('role', ROLES)
def test_wrong_length_draws_unknown_rsp(iut, role):
    """Verify that a PDU without the 34-octet CtrData is not interpreted and is answered
    with LL_UNKNOWN_RSP (Vol 6, Part B, 2.4.2). Runs for both roles.
    """
    dut = iut(role)
    assert receive_mode(dut) == ErrorCode.SUCCESS
    dut.event_prepare()
    dut.lt_tx(indication(event=dut.event_counter)[:-1])
    dut.event_done()
    dut.event_prepare()
    dut.lt_rx(Opcode.LL_UNKNOWN_RSP, unknown_rsp(Opcode.LL_PERIODIC_SYNC_IND))
    dut.tx_ack()
    assert not transfers(dut)


def test_without_recipient_feature_draws_unknown_rsp(central):
    """Without the Recipient feature, LL_PERIODIC_SYNC_IND is unknown (Vol 6, Part B,
    2.4.2, 4.6.24).
    """
    central.link.features &= ~RECIPIENT
    central.event_prepare()
    central.lt_tx(indication(event=central.event_counter))
    central.event_done()
    central.event_prepare()
    central.lt_rx(Opcode.LL_UNKNOWN_RSP, unknown_rsp(Opcode.LL_PERIODIC_SYNC_IND))


def test_no_free_sync_reports_capacity_failure(central):
    """Verify that when every sync handle is in use, the recipient notifies the Host of
    the failed synchronization with status 0x07 and Sync_Handle zero (Vol 6, Part B,
    5.1.13; Vol 4, Part E, 7.7.65.24).
    """
    for handle in range(1, central.link.config.max_periodic_syncs + 1):
        central.link.syncs[handle] = PeriodicSync(
            IDENTITY, handle % 16, 10**6, 10**12, established=True, handle=handle
        )
    assert receive_mode(central) == ErrorCode.SUCCESS
    deliver(central, indication(event=central.event_counter))
    central.ut_rx(
        RECEIVED,
        status=ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR,
        connection_handle=central.handle,
        service_data=SERVICE_DATA,
        sync_handle=0,
        advertising_sid=3,
        advertiser_address=ADVERTISER,
        periodic_advertising_interval=PERIODIC_INTERVAL,
    )
    assert not transfers(central)


# ---------------------------------------------------------------------------
# Transfer mode commands
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    'mode,skip,timeout,cte,status',
    [
        (4, 0, 100, 0, ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR),
        (2, 0x01F4, 100, 0, ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (2, 0, 0x0009, 0, ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (2, 0, 0x4001, 0, ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (2, 0, 100, 0x17, ErrorCode.COMMAND_DISALLOWED_ERROR),
        (2, 0, 100, 0x1F, ErrorCode.COMMAND_DISALLOWED_ERROR),
        (2, 0, 100, 0x08, ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR),
        (2, 0, 100, 0x01, ErrorCode.SUCCESS),
        (2, 0, 100, 0x16, ErrorCode.SUCCESS),
        (3, 0x01F3, 0x4000, 0, ErrorCode.SUCCESS),
    ],
    ids=[
        'mode-rfu',
        'skip',
        'timeout-low',
        'timeout-high',
        'cte-all',
        'cte-all-and-reserved',
        'cte-reserved',
        'cte-aoa',
        'cte-aod-and-none',
        'mode3-limits',
    ],
)
def test_transfer_parameter_checks(central, mode, skip, timeout, cte, status):
    """Transfer mode parameters are validated for both commands (Vol 4, Part E, 7.8.91,
    7.8.92).
    """
    result = transfer_parameters(central, mode, skip, timeout, cte)
    assert (result.status, result.connection_handle) == (status, central.handle)
    assert default_parameters(central, mode, skip, timeout, cte).status == status


def test_transfer_parameters_unknown_connection(central):
    """The per-connection mode needs a current connection (Vol 4, Part E, 7.8.91)."""
    result = transfer_parameters(central, handle=0x0EFF)
    assert result.status == ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
    assert result.connection_handle == 0x0EFF


def test_default_mode_applies_to_later_connections(iut):
    """The default mode applies to connections created after the command (Vol 4, Part E,
    7.8.92).
    """
    first = iut(CENTRAL)
    assert default_parameters(first).status == ErrorCode.SUCCESS
    second = iut(PERIPHERAL)
    deliver(first, indication(event=first.event_counter, sid=1))
    assert not transfers(first)
    deliver(second, indication(event=second.event_counter, sid=2))
    (sync,) = transfers(second).values()
    assert sync.transfer.connection_handle == second.handle
