# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Periodic advertising and synchronization (Core Vol 6, Part B, 4.4.2.12,
4.4.5; Vol 4, Part E, 7.8.61-7.8.71, 7.8.88).

Matrix: advertiser {train timing, SyncInfo, chain, CSA #2, data update, enable
rules}; synchronizer {acquire via SyncInfo, establish, report, skip, loss,
6-event failure, cancel, terminate, list, channel-map ACAD, receive enable}.

Scenarios use the scripted radio in ``air/harness.py``. The advertiser
half drives the IUT as a periodic advertiser and reads AUX_SYNC_IND trains on the
periodic access address. The synchronizer half uses the ``Train`` helper as a
Lower Tester periodic advertiser: it announces via ADV_EXT_IND + AUX_ADV_IND
SyncInfo, then schedules AUX_SYNC_IND events on CSA #2 channels. Extended
advertising itself is in ``extended_advertising_test.py``; ownership races around
syncs are in ``lifetime_test.py``.
"""

import pytest

from bscontroller.hci import HCI_LE_SCAN_INTERVAL_UNIT_US
from bscontroller.linklayer import (
    LL_DATA_CHANNEL_MAP_ALL,
    LL_EVENT_COUNTER_MASK,
    LL_PERIODIC_INTERVAL_UNIT_US,
    LL_PERIODIC_SYNC_ESTABLISHMENT_EVENTS,
)
from bscontroller.linklayer.advertising_pdu import AuxPtr, ExtendedPdu, SyncInfo
from bscontroller.linklayer.channel_selection import channel_selection_2
from bscontroller.linklayer.pdu import PDU_ADV_ADI_DID_BITS, PDU_ADV_ADI_DID_MASK
from bscontroller.radio.base import Phy
from tests.support import AD_CHANNEL_MAP_UPDATE_INDICATION, advertising_data
from tests.unit.linklayer.air.advertising import (
    configure_extended,
    create_extended_connection,
    enable_extended,
    split_primary_auxiliary,
)
from tests.unit.linklayer.air.harness import OTHER, PEER, ErrorCode, hci, scan_window
from tests.unit.linklayer.air.periodic import (
    AUX_CHANNEL,
    PERIODIC_REPORT,
    Train,
    drain_periodic,
)
from tests.unit.linklayer.periodic import PERIODIC_INTERVAL, SYNC_AA, SYNC_CRC

Operation = hci.HCI_LE_Set_Extended_Advertising_Data_Command.Operation
Options = hci.HCI_LE_Periodic_Advertising_Create_Sync_Command.Options
PERIODIC_US = PERIODIC_INTERVAL * LL_PERIODIC_INTERVAL_UNIT_US
ESTABLISHED = hci.HCI_LE_Periodic_Advertising_Sync_Established_Event
LOST = hci.HCI_LE_Periodic_Advertising_Sync_Lost_Event
WINDOW = 160
WINDOW_US = WINDOW * HCI_LE_SCAN_INTERVAL_UNIT_US


# ---------------------------------------------------------------------------
# Periodic advertiser
# ---------------------------------------------------------------------------
def periodic(iut, data=b'', *, enable=True):
    configure_extended(iut)
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(
            0, PERIODIC_INTERVAL, PERIODIC_INTERVAL, 0
        )
    )
    if data:
        iut.ut(
            hci.HCI_LE_Set_Periodic_Advertising_Data_Command(
                0, Operation.COMPLETE_DATA, data
            )
        )
    if enable:
        iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))


def trains(packets, item):
    return [packet for packet in packets if packet.access_address == item.periodic_aa]


def test_periodic_train_interval_and_csa2_channels(iut):
    """The periodic train runs at a fixed interval on CSA #2 channels (Vol 6, Part B,
    4.4.2.12, 4.5.8).
    """
    periodic(iut, b'periodic')
    item = iut.link.advertisers[0]
    iut.run(5 * PERIODIC_US)
    train = trains(iut.lt_rx_all(), item)
    assert len(train) >= 4
    starts = [packet.start_us for packet in train]
    assert all(b - a == PERIODIC_US for a, b in zip(starts, starts[1:]))
    for counter, packet in enumerate(train):
        assert packet.channel == channel_selection_2(
            counter, item.periodic_aa, LL_DATA_CHANNEL_MAP_ALL
        )
        assert packet.ext.data == b'periodic' and packet.ext.address is None


@pytest.mark.parametrize('action', ['continue', 'toggle-primary', 'restart-periodic'])
def test_periodic_chain_for_long_data(iut, action):
    """Transmit a chained periodic advertisement (Vol 6, Part B, 4.4.2.12)."""
    data = bytes(range(250)) * 2
    configure_extended(iut)
    iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 400, 400, 0))
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Data_Command(
            0, Operation.FIRST_FRAGMENT, data[:250]
        )
    )
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Data_Command(
            0, Operation.LAST_FRAGMENT, data[250:]
        )
    )
    iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
    item = iut.link.advertisers[0]
    event = iut.link.advance_to_us(item.periodic_next_us)
    with iut.pause_radio(event, 'transmit'):
        if action == 'restart-periodic':
            iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0, 0))
            iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0))
        elif action == 'toggle-primary':
            enable_extended(iut)
            enable_extended(iut, on=0)
        anchor = item.periodic_next_us
    train = iut.lt_rx_all()
    if action == 'restart-periodic':
        assert train == []
        assert item.periodic_next_us == anchor
        assert item.periodic_counter == 0 and item.periodic_last_counter is None
        iut.run_until(anchor)
        train = iut.lt_rx_all()
    assert b''.join(packet.ext.data for packet in train) == data
    assert train[0].ext.aux_ptr is not None and train[-1].ext.aux_ptr is None
    assert item.periodic_counter == 1 and item.periodic_last_counter == 0


def test_aux_adv_ind_carries_syncinfo_to_the_train(iut):
    """Verify that when extended advertising is enabled alongside a periodic train the
    AUX_ADV_IND carries a SyncInfo whose access address, CRC init, interval, offset and
    event counter line up with the next train event (Vol 6, Part B, 2.3.4.6, 4.4.2.12).
    """
    periodic(iut, b'p')
    enable_extended(iut)
    item = iut.link.advertisers[0]
    iut.run(3 * PERIODIC_US)
    packets = iut.lt_rx_all()
    _, auxiliary = split_primary_auxiliary(
        [packet for packet in packets if packet.access_address is None]
    )
    train = trains(packets, item)
    aux = auxiliary[0]
    info = aux.ext.sync_info
    assert (
        info.access_address == item.periodic_aa and info.crc_init == item.periodic_crc
    )
    assert info.interval == PERIODIC_INTERVAL
    anchor = aux.start_us + info.offset_us
    following = next(packet for packet in train if packet.start_us >= aux.start_us)
    assert anchor <= following.start_us < anchor + info.unit_us
    assert (info.event_counter - train.index(following)) & LL_EVENT_COUNTER_MASK == 0


def test_periodic_data_update_while_enabled(iut):
    """Updating periodic data while enabled takes effect on a later event (Vol 4, Part
    E, 7.8.62).
    """
    periodic(iut, b'old')
    item = iut.link.advertisers[0]
    iut.run(PERIODIC_US + 1)
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Data_Command(
            0, Operation.COMPLETE_DATA, b'new'
        )
    )
    iut.run(2 * PERIODIC_US)
    assert trains(iut.lt_rx_all(), item)[-1].ext.data == b'new'


def test_periodic_disable_stops_train(iut):
    """Disabling periodic advertising stops the train (Vol 4, Part E, 7.8.63)."""
    periodic(iut)
    item = iut.link.advertisers[0]
    iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0, 0))
    iut.run(3 * PERIODIC_US)
    assert not trains(iut.lt_rx_all(), item)


@pytest.mark.parametrize(
    'properties',
    [
        hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.AdvertisingProperties.CONNECTABLE_ADVERTISING,
        hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.AdvertisingProperties.SCANNABLE_ADVERTISING,
        hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.AdvertisingProperties.ANONYMOUS_ADVERTISING,
    ],
)
def test_periodic_requires_nonconnectable_nonscannable_identified_set(iut, properties):
    """Periodic parameters require a non-connectable, non-scannable, identified set (Vol
    4, Part E, 7.8.61).
    """
    configure_extended(iut, properties)
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_periodic_commands_require_existing_set(iut):
    """Verify that Set Periodic Advertising Parameters, Data and Enable each reject a
    handle for which no advertising set exists (Vol 4, Part E, 7.8.61-7.8.63).
    """
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(7, 80, 80, 0),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Data_Command(
            7, Operation.COMPLETE_DATA, b''
        ),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 7),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )


def test_periodic_enable_without_parameters_is_disallowed(iut):
    """Enabling periodic advertising without parameters is disallowed (Vol 4, Part E,
    7.8.63).
    """
    configure_extended(iut)
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(1, 0),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )


def test_periodic_parameters_disallowed_while_enabled(iut):
    """Periodic parameters and set removal are disallowed while the train runs (Vol 4,
    Part E, 7.8.61, 7.8.59).
    """
    periodic(iut)
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 80, 80, 0),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    # A periodic set cannot be removed while its train is running.
    iut.ut(
        hci.HCI_LE_Remove_Advertising_Set_Command(0), ErrorCode.COMMAND_DISALLOWED_ERROR
    )


@pytest.mark.parametrize('interval', [(5, 5), (80, 40)])
def test_periodic_interval_validation(iut, interval):
    """Set Periodic Advertising Parameters rejects invalid interval ranges (Vol 4, Part
    E, 7.8.61).
    """
    configure_extended(iut)
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, *interval, 0),
        ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR,
    )


def test_periodic_data_too_long_for_interval(iut):
    """Verify that each periodic data fragment is checked against the interval's airtime
    budget, so a sequence that overflows is rejected with Packet Too Long, all buffered
    data is discarded, and the aborted sequence cannot be resumed (Vol 4, Part E,
    7.8.62).
    """
    configure_extended(iut)
    # 7.5 ms: 750 octets (6.9 ms of chain + T_MAFS) fit, 1000 do not.
    iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 6, 6, 0))
    command = hci.HCI_LE_Set_Periodic_Advertising_Data_Command
    iut.ut(command(0, Operation.FIRST_FRAGMENT, bytes(250)))
    iut.ut(command(0, Operation.INTERMEDIATE_FRAGMENT, bytes(250)))
    iut.ut(command(0, Operation.INTERMEDIATE_FRAGMENT, bytes(250)))
    iut.ut(
        command(0, Operation.LAST_FRAGMENT, bytes(250)),
        ErrorCode.PACKET_TOO_LONG_ERROR,
    )
    # All data is discarded, and the sequence cannot be resumed.
    assert bytes(iut.link.advertisers[0].periodic_data) == b''
    iut.ut(
        command(0, Operation.LAST_FRAGMENT, bytes(1)),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )


def test_periodic_adi_in_sync_and_chain(iut):
    """Verify that a train enabled with Include ADI puts an ADI field with the set's SID
    and the periodic DID in AUX_SYNC_IND and in every AUX_CHAIN_IND, and that the data
    still reassembles (Vol 6, Part B, 2.3.1.7, 2.3.1.8, 4.6.34; Vol 4, Part E, 7.8.63).
    """
    data = bytes(range(250)) * 2
    configure_extended(iut)
    iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Parameters_Command(0, 400, 400, 0))
    command = hci.HCI_LE_Set_Periodic_Advertising_Data_Command
    iut.ut(command(0, Operation.FIRST_FRAGMENT, data[:250]))
    iut.ut(command(0, Operation.LAST_FRAGMENT, data[250:]))
    iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0b11, 0))
    item = iut.link.advertisers[0]
    iut.run(400 * LL_PERIODIC_INTERVAL_UNIT_US + 10_000)
    train = trains(iut.lt_rx_all(), item)
    assert len(train) > 1
    assert b''.join(packet.ext.data for packet in train) == data
    adi = item.sid << PDU_ADV_ADI_DID_BITS | item.periodic_did
    assert all(packet.ext.adi == adi for packet in train)


def test_periodic_did_follows_periodic_data_only(iut):
    """Verify on air that Operation 0x04 and new periodic data each give AUX_SYNC_IND a
    new DID with the same SID, while the set's AUX_ADV_IND keeps its ADI (Vol 6, Part B,
    4.4.2.11; Vol 4, Part E, 7.8.62).
    """
    periodic(iut, b'periodic', enable=False)
    iut.ut(hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0b11, 0))
    enable_extended(iut)
    item = iut.link.advertisers[0]
    command = hci.HCI_LE_Set_Periodic_Advertising_Data_Command
    dids, auxiliary_adis = [], set()
    for update in (
        None,
        command(0, Operation.UNCHANGED_DATA, b''),
        command(0, Operation.COMPLETE_DATA, b'periodic'),
    ):
        if update is not None:
            iut.ut(update)
        iut.run(PERIODIC_US)
        packets = iut.lt_rx_all()
        last = trains(packets, item)[-1]
        assert last.ext.data == b'periodic'
        assert last.ext.adi >> PDU_ADV_ADI_DID_BITS == item.sid
        dids.append(last.ext.adi & PDU_ADV_ADI_DID_MASK)
        _, auxiliary = split_primary_auxiliary(
            [packet for packet in packets if packet.access_address is None]
        )
        auxiliary_adis |= {packet.ext.adi for packet in auxiliary}
    assert dids[0] != dids[1] and dids[1] != dids[2]
    assert len(auxiliary_adis) == 1


# ---------------------------------------------------------------------------
# Synchronizer: Lower Tester advertises a periodic train
# ---------------------------------------------------------------------------


def create_sync(
    iut,
    *,
    address=PEER,
    sid=3,
    skip=0,
    timeout=100,
    options=0,
    status=ErrorCode.SUCCESS,
):
    iut.ut(
        hci.HCI_LE_Periodic_Advertising_Create_Sync_Command(
            options, sid, address.address_type, address, skip, timeout, 0
        ),
        status,
    )


def enable_sync_scan(iut):
    # A passive scan with an empty accept list suppresses unrelated Host reports.
    iut.ut(
        hci.HCI_LE_Set_Extended_Scan_Parameters_Command(
            0, 1, 1, [0], [WINDOW], [WINDOW]
        )
    )
    iut.ut(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 0, 0, 0))


def acquire(iut, train, **sync):
    """Deliver SyncInfo and stop before the first train event it announced."""
    enable_sync_scan(iut)
    create_sync(iut, **sync)
    train.announce()
    iut.run(10_000)
    assert iut.link.sync is not None and iut.link.sync.info is not None
    return train.first_anchor()


def establish(iut, train, data=b'first', **sync):
    acquire(iut, train, **sync)
    train.send(data)
    train.run_through()
    event = iut.ut_rx(
        ESTABLISHED,
        status=0,
        advertiser_address=train.address,
        advertising_sid=train.sid,
    )
    iut.ut(hci.HCI_LE_Set_Extended_Scan_Enable_Command(0, 0, 0, 0))
    return event


@pytest.mark.parametrize('occurrence', [1, 2], ids=['primary', 'auxiliary'])
@pytest.mark.parametrize('restart', ['scan', 'sync'])
def test_scan_and_sync_have_independent_receive_lifetimes(iut, restart, occurrence):
    """Receive one advertising event for scanning and periodic sync acquisition (Vol 4,
    Part E, 7.8.65, 7.8.67).
    """
    iut.ut(
        hci.HCI_LE_Set_Extended_Scan_Parameters_Command(
            0, 0, 1, [0], [WINDOW], [WINDOW]
        )
    )
    iut.ut(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 0, 0, 0))
    create_sync(iut)
    train = Train(iut)
    train.announce()
    window = scan_window(iut.link, iut.link.scan, iut.now_us + WINDOW_US)
    with iut.pause_radio(window, 'receive', occurrence=occurrence):
        if restart == 'scan':
            iut.ut(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 0, 0, 0))
        else:
            iut.ut(hci.HCI_LE_Periodic_Advertising_Create_Sync_Cancel_Command())
            create_sync(iut)
    if restart == 'scan':
        iut.ut_rx_q_is_empty()
    else:
        iut.ut_rx(ESTABLISHED, status=ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR)
        iut.ut_rx_report(address=PEER, advertising_sid=train.sid)
        assert iut.link.sync.info is None
        train.announce()
        iut.run(10_000)
        iut.ut_rx_report(address=PEER, advertising_sid=train.sid)
    assert iut.link.sync.info is not None
    train.first_anchor()
    train.send(b'first')
    train.run_through()
    iut.ut_rx(ESTABLISHED, status=0, advertiser_address=PEER)
    assert drain_periodic(iut) == [b'first']
    iut.ut_rx_q_is_empty()


def test_zero_syncinfo_offset_is_reported_but_not_acquired(iut):
    """A zero SyncInfo offset is reported but cannot start a sync (Vol 6, Part B,
    2.3.4.6, 4.4.3.4).
    """
    iut.ut(
        hci.HCI_LE_Set_Extended_Scan_Parameters_Command(
            0, 0, 1, [0], [WINDOW], [WINDOW]
        )
    )
    iut.ut(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 0, 0, 0))
    create_sync(iut)
    train = Train(iut)
    train.announce(0)
    iut.run(10_000)
    iut.ut_rx_report(
        address=PEER,
        advertising_sid=train.sid,
        periodic_advertising_interval=PERIODIC_INTERVAL,
    )
    assert iut.link.sync.info is None
    train.announce()
    iut.run(10_000)
    assert iut.link.sync.info is not None


@pytest.mark.parametrize(
    'disable_after_info', [False, True], ids=['initially-off', 'after-syncinfo']
)
def test_pending_sync_waits_for_enabled_scanning(iut, disable_after_info):
    """A pending request may span a disabled scanner (Vol 4, Part E, 7.8.67)."""
    train = Train(iut)
    create_sync(iut)
    if disable_after_info:
        enable_sync_scan(iut)
        train.announce()
        iut.run(10_000)
        train.first_anchor()
        iut.ut(hci.HCI_LE_Set_Extended_Scan_Enable_Command(0, 0, 0, 0))
        train.send(b'off')
        train.run_through()
    else:
        train.announce()
        iut.run(10_000)
    assert iut.link.sync is not None and iut.link.sync.info is None
    assert len(iut.radio.delivered) == (2 if disable_after_info else 0)
    iut.ut_rx_q_is_empty()
    # These Lower Tester transmissions elapsed without a receive operation.
    iut.radio.script.clear()
    enable_sync_scan(iut)
    train.announce()
    iut.run(10_000)
    train.first_anchor()
    train.send(b'on')
    train.run_through()
    iut.ut_rx(ESTABLISHED, status=0)
    assert drain_periodic(iut) == [b'on']
    iut.ut(hci.HCI_LE_Set_Extended_Scan_Enable_Command(0, 0, 0, 0))
    train.send(b'next')
    train.run_through()
    assert drain_periodic(iut) == [b'next']


def test_initiating_does_not_acquire_a_periodic_train_with_scanning_off(iut):
    """The initiator's primary RX cannot substitute for scan enable (HCI 7.8.67)."""
    create_sync(iut)
    create_extended_connection(iut)
    train = Train(iut)
    train.announce()
    iut.run(10_000)
    assert iut.radio.delivered
    assert iut.link.sync.info is None
    iut.ut_rx_q_is_empty()


def test_sync_established_and_reports(iut):
    """A sync establishes and reports each periodic event (Vol 6, Part B, 4.4.5; Vol 4,
    Part E, 7.7.65.14-7.7.65.15).
    """
    train = Train(iut)
    event = establish(iut, train)
    assert event.periodic_advertising_interval == PERIODIC_INTERVAL
    assert event.advertiser_phy == Phy.LE_1M
    iut.ut_rx(
        PERIODIC_REPORT, sync_handle=event.sync_handle, data=b'first', data_status=0
    )
    for data in (b'second', b'third'):
        train.send(data)
        train.run_through()
        iut.ut_rx(PERIODIC_REPORT, data=data)
    iut.ut_rx_q_is_empty()


def test_sync_listens_on_csa2_channel_with_train_access_address(iut):
    """Verify that after establishment the synchronizer opens its periodic listen
    windows on the CSA #2 channels derived from the train's event counter and access
    address, including across the event-counter wrap (Vol 6, Part B, 4.4.5, 4.5.8).
    """
    train = Train(iut, counter=LL_EVENT_COUNTER_MASK - 1)
    establish(iut, train)
    drain_periodic(iut)
    for _ in range(3):
        train.send(b'x')
        train.run_through()
    listens = [
        entry
        for entry in iut.radio.listens
        if entry[2] not in (37, 38, 39, AUX_CHANNEL)
    ]
    expected = [
        channel_selection_2(
            (LL_EVENT_COUNTER_MASK - 1 + index) & LL_EVENT_COUNTER_MASK,
            SYNC_AA,
            LL_DATA_CHANNEL_MAP_ALL,
        )
        for index in range(4)
    ]
    assert [entry[2] for entry in listens[:4]] == expected


def test_sync_reports_chain_in_fragments(iut):
    """Verify that the synchronizer follows an AUX_CHAIN_IND off a periodic event and
    reports the head as incomplete then the tail as complete (Vol 6, Part B, 4.4.5; Vol
    4, Part E, 7.7.65.15).
    """
    train = Train(iut)
    establish(iut, train, data=b'')
    iut.events.clear()
    train.send(b'head', aux_ptr=AuxPtr(AUX_CHANNEL, 3000), rssi=-45)
    iut.lt_tx(
        ExtendedPdu(data=b'tail'),
        channel=AUX_CHANNEL,
        after=3000,
        rssi=-69,
        access_address=SYNC_AA,
    )
    train.run_through()
    iut.ut_rx(PERIODIC_REPORT, data=b'head', data_status=1, rssi=-45)
    iut.ut_rx(PERIODIC_REPORT, data=b'tail', data_status=0, rssi=-69)


def test_periodic_receive_window_follows_the_current_sleep_clock_accuracy(iut):
    """Receive a periodic packet early by 50 us after switching to 500 ppm
    (Vol 6, Part B, 4.2.4 and 4.4.5.1).
    """
    train = Train(iut)
    establish(iut, train)
    drain_periodic(iut)
    iut.ut(hci.HCI_LE_Modify_Sleep_Clock_Accuracy_Command(1))

    anchor = train.anchor_us
    train.anchor_us -= 50
    train.send(b'early')
    iut.run_until(anchor + 2_000)

    iut.ut_rx(PERIODIC_REPORT, data=b'early')
    # 100 ms at 50 ppm peer + 500 ppm local, plus 16 us of jitter.
    assert iut.radio.listens[-1][0] == anchor - 71


@pytest.mark.parametrize('skip', [0, 2])
def test_skip_is_applied_only_after_establishment(iut, skip):
    """Periodic skip reduces listens only after the sync is established (Vol 6, Part B,
    4.4.5; Vol 4, Part E, 7.8.67).
    """
    train = Train(iut)
    establish(iut, train, skip=skip)
    drain_periodic(iut)
    before = len(iut.radio.listens)
    for _ in range(3 * (skip + 1)):
        train.send(b'x')
    train.run_through()
    sync_listens = [
        entry for entry in iut.radio.listens[before:] if entry[2] != AUX_CHANNEL
    ]
    assert len(sync_listens) == 3


def test_six_missed_events_fail_establishment(iut):
    """Six missed events fail sync establishment (Vol 6, Part B, 4.4.5)."""
    train = Train(iut)
    acquire(iut, train)
    for _ in range(LL_PERIODIC_SYNC_ESTABLISHMENT_EVENTS):
        train.send(skip=True)
    train.run_through()
    iut.run(train.interval_us)
    iut.ut_rx(
        ESTABLISHED,
        status=ErrorCode.CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR,
        sync_handle=0,
    )
    iut.ut_rx_q_is_empty()
    assert not iut.ll.discovery.synchronizing


def test_late_first_packet_still_establishes(iut):
    """A first packet within the establishment window still establishes (Vol 6, Part B,
    4.4.5).
    """
    train = Train(iut)
    acquire(iut, train)
    for _ in range(LL_PERIODIC_SYNC_ESTABLISHMENT_EVENTS - 1):
        train.send(skip=True)
    train.send(b'late')
    train.run_through()
    iut.ut_rx(ESTABLISHED, status=0)


def test_sync_lost_after_timeout(iut):
    """A sync is lost after the sync timeout with no reception (Vol 6, Part B, 4.4.5;
    Vol 4, Part E, 7.7.65.16).
    """
    train = Train(iut)
    establish(iut, train, timeout=20)  # 200 ms
    drain_periodic(iut)
    for _ in range(4):
        train.send(skip=True)
    train.run_through()
    event = iut.ut_rx(LOST)
    assert event.sync_handle not in iut.link.syncs


def test_reception_refreshes_sync_timeout(iut):
    """Receiving periodic events keeps the sync alive past its timeout (Vol 6, Part B,
    4.4.5).
    """
    train = Train(iut)
    establish(iut, train, timeout=20)
    for _ in range(6):
        train.send(b'x')
    train.run_through()
    assert not [event for event in iut.events if isinstance(event, LOST)]


@pytest.mark.parametrize('use_list', [False, True])
def test_other_advertiser_or_sid_is_not_acquired(iut, use_list):
    """SyncInfo from the wrong advertiser or SID is not acquired (Vol 6, Part B, 4.4.5;
    Vol 4, Part E, 7.8.67).
    """
    if use_list:
        iut.ut(
            hci.HCI_LE_Add_Device_To_Periodic_Advertiser_List_Command(
                OTHER.address_type, OTHER, 3
            )
        )
    train = Train(iut, address=PEER, sid=4)
    enable_sync_scan(iut)
    create_sync(iut, options=Options.USE_PERIODIC_ADVERTISER_LIST if use_list else 0)
    train.announce()
    iut.run(WINDOW_US)
    assert iut.link.sync.info is None


def test_periodic_advertiser_list_acquisition(iut):
    """A sync created from the Periodic Advertiser List acquires a listed train (Vol 4,
    Part E, 7.8.67, 7.8.70).
    """
    iut.ut(
        hci.HCI_LE_Add_Device_To_Periodic_Advertiser_List_Command(
            PEER.address_type, PEER, 3
        )
    )
    train = Train(iut)
    acquire(
        iut, train, address=OTHER, sid=9, options=Options.USE_PERIODIC_ADVERTISER_LIST
    )
    train.send(b'x')
    train.run_through()
    iut.ut_rx(ESTABLISHED, status=0, advertiser_address=PEER, advertising_sid=3)


def test_reports_disabled_at_creation_and_reenabled(iut):
    """Verify that a sync created with reporting initially disabled produces no reports,
    that Set Periodic Advertising Receive Enable with reporting on starts them, and that
    disabling again stops them (Vol 4, Part E, 7.8.67, 7.8.88).
    """
    train = Train(iut)
    event = establish(iut, train, options=Options.REPORTING_INITIALLY_DISABLED)
    iut.ut_rx_q_is_empty()
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(event.sync_handle, 1)
    )
    train.send(b'now')
    train.run_through()
    iut.ut_rx(PERIODIC_REPORT, data=b'now')
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(event.sync_handle, 0)
    )
    train.send(b'quiet')
    train.run_through()
    iut.ut_rx_q_is_empty()


def adi(did, sid=3):
    return sid << PDU_ADV_ADI_DID_BITS | did


def test_duplicate_filtering_initially_enabled(iut):
    """Create Sync bit 2 filters reports that repeat the last reported ADI (Vol 4, Part
    E, 7.8.67; Vol 6, Part B, 4.4.5.1.1).
    """
    train = Train(iut)
    acquire(iut, train, options=Options.DUPLICATE_FILTERING_INITIALLY_ENABLED)
    train.send(b'a', adi=adi(5))
    train.run_through()
    iut.ut_rx(ESTABLISHED, status=0)
    for data, did in ((b'a', 5), (b'a', 5), (b'b', 6), (b'b', 6)):
        train.send(data, adi=adi(did))
    train.send(b'c')
    train.send(b'c')
    train.run_through()
    assert drain_periodic(iut) == [b'a', b'b', b'c', b'c']
    iut.ut_rx_q_is_empty()


def test_reporting_initially_disabled_ignores_duplicate_filtering(iut):
    """Create Sync ignores bit 2 when bit 1 disables reporting (Vol 4, Part E,
    7.8.67).
    """
    train = Train(iut)
    event = establish(
        iut,
        train,
        options=Options.REPORTING_INITIALLY_DISABLED
        | Options.DUPLICATE_FILTERING_INITIALLY_ENABLED,
    )
    iut.ut_rx_q_is_empty()
    sync = iut.link.syncs[event.sync_handle]
    assert not sync.reports_enabled and not sync.filter_duplicates


def test_receive_enable_toggles_duplicate_filtering(iut):
    """Verify that enabling filtering on a running sync suppresses data that was already
    reported, reports a new DID once, and that disabling it reports every event again
    (Vol 4, Part E, 7.8.88; Vol 6, Part B, 4.4.5.1.1).
    """
    train = Train(iut)
    acquire(iut, train)
    train.send(b'a', adi=adi(5))
    train.run_through()
    handle = iut.ut_rx(ESTABLISHED, status=0).sync_handle
    train.send(b'a', adi=adi(5))
    train.run_through()
    assert drain_periodic(iut) == [b'a', b'a']
    receive_enable = hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command
    iut.ut(receive_enable(handle, 0b11))
    for data, did in ((b'a', 5), (b'b', 6), (b'b', 6)):
        train.send(data, adi=adi(did))
    train.run_through()
    assert drain_periodic(iut) == [b'b']
    iut.ut(receive_enable(handle, 0b01))
    for _ in range(2):
        train.send(b'b', adi=adi(6))
    train.run_through()
    assert drain_periodic(iut) == [b'b', b'b']


def test_truncated_report_clears_the_duplicate_record(iut):
    """Verify that a truncated report becomes the train's previous report without
    filtering anything: the next copy of its data is reported, and so is the DID
    reported before it. Complete data is then filtered as usual (Vol 6, Part B,
    4.4.5.1.1 and 4.4.3.5; Vol 4, Part E, 7.7.65.15).
    """

    def truncated(did):
        train.send(b'head', adi=adi(did), aux_ptr=AuxPtr(AUX_CHANNEL, 3000))

    train = Train(iut)
    acquire(iut, train, options=Options.DUPLICATE_FILTERING_INITIALLY_ENABLED)
    train.send(b'a', adi=adi(5))
    train.run_through()
    iut.ut_rx(ESTABLISHED, status=0)
    iut.ut_rx(PERIODIC_REPORT, data=b'a', data_status=0)
    truncated(7)
    for _ in range(2):
        train.send(b'full', adi=adi(7))
    truncated(9)
    train.send(b'full', adi=adi(7))
    train.run_through()
    for _ in range(2):
        iut.ut_rx(PERIODIC_REPORT, data=b'head', data_status=1)
        iut.ut_rx(PERIODIC_REPORT, data=b'', data_status=2)
        iut.ut_rx(PERIODIC_REPORT, data=b'full', data_status=0)
    iut.ut_rx_q_is_empty()


def test_reporting_disabled_skips_the_chain(iut):
    """Verify that while reporting is disabled the synchronizer receives only
    AUX_SYNC_IND, which keeps it synchronized, and does not listen for the chain, whose
    data it would not report (Vol 6, Part B, 4.4.5.1.1).
    """
    train = Train(iut)
    event = establish(iut, train, options=Options.REPORTING_INITIALLY_DISABLED)

    def chain_listens():
        mark, anchor = len(iut.radio.listens), train.anchor_us
        train.send(b'head', aux_ptr=AuxPtr(AUX_CHANNEL, 3000))
        iut.run_until(anchor + 10_000)
        return [entry for entry in iut.radio.listens[mark:] if entry[0] > anchor]

    assert chain_listens() == []
    iut.ut_rx_q_is_empty()
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(event.sync_handle, 1)
    )
    assert [channel for _, _, channel, _ in chain_listens()] == [AUX_CHANNEL]
    iut.ut_rx(PERIODIC_REPORT, data=b'head', data_status=1)
    iut.ut_rx(PERIODIC_REPORT, data=b'', data_status=2)
    iut.ut_rx_q_is_empty()


def test_receive_enable_validation(iut):
    """Verify that Set Periodic Advertising Receive Enable reports Unknown Advertising
    Identifier for an unknown sync handle, accepts the reporting and duplicate-filtering
    bits, and reports Unsupported Feature for a reserved bit (Vol 4, Part E, 7.8.88).
    """
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(5, 1),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    train = Train(iut)
    event = establish(iut, train)
    sync = iut.link.syncs[event.sync_handle]
    for enable in range(4):
        iut.ut(
            hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(
                event.sync_handle, enable
            )
        )
        assert (sync.reports_enabled, sync.filter_duplicates) == (
            bool(enable & 1),
            bool(enable & 2),
        )
    iut.ut(
        hci.HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(
            event.sync_handle, 0b100
        ),
        ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
    )


def test_terminate_sync(iut):
    """Terminating a sync stops reports and frees the handle (Vol 4, Part E, 7.8.69)."""
    train = Train(iut)
    event = establish(iut, train)
    drain_periodic(iut)
    iut.ut(hci.HCI_LE_Periodic_Advertising_Terminate_Sync_Command(event.sync_handle))
    train.send(b'after')
    train.run_through()
    iut.ut_rx_q_is_empty()
    iut.ut(
        hci.HCI_LE_Periodic_Advertising_Terminate_Sync_Command(event.sync_handle),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )


def test_cancel_pending_sync(iut):
    """Cancelling a pending Create Sync reports it and locks a second cancel (Vol 4,
    Part E, 7.8.68).
    """
    create_sync(iut)
    iut.ut(hci.HCI_LE_Periodic_Advertising_Create_Sync_Cancel_Command())
    iut.run(1)
    iut.ut_rx(ESTABLISHED, status=ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR)
    iut.ut(
        hci.HCI_LE_Periodic_Advertising_Create_Sync_Cancel_Command(),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )


def test_create_sync_rules(iut):
    """Create Sync enforces one pending request and no duplicate sync (Vol 4, Part E,
    7.8.67).
    """
    create_sync(iut)
    create_sync(iut, status=ErrorCode.COMMAND_DISALLOWED_ERROR)
    iut.ut(hci.HCI_LE_Periodic_Advertising_Create_Sync_Cancel_Command())
    iut.run(1)
    iut.events.clear()
    train = Train(iut)
    establish(iut, train)
    create_sync(iut, status=ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR)


@pytest.mark.parametrize(
    'changes,status',
    [
        (dict(timeout=9), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (dict(skip=0x01F4), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (dict(sid=16), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR),
        (dict(options=1 << 3), ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR),
    ],
)
def test_create_sync_validation(iut, changes, status):
    """Create Sync rejects invalid and unsupported parameters (Vol 4, Part E,
    7.8.67).
    """
    create_sync(iut, status=status, **changes)
    assert not iut.ll.discovery.synchronizing


def test_periodic_list_edits_and_lock(iut):
    """Verify that the Periodic Advertiser List fills to its reported size, rejects a
    duplicate add, rejects an add past capacity, supports remove with an unknown-remove
    error, rejects an invalid address type, and is locked for add and clear while a
    Create Sync is pending (Vol 4, Part E, 7.8.70-7.8.72).
    """
    add = hci.HCI_LE_Add_Device_To_Periodic_Advertiser_List_Command
    remove = hci.HCI_LE_Remove_Device_From_Periodic_Advertiser_List_Command
    size = iut.ut(
        hci.HCI_LE_Read_Periodic_Advertiser_List_Size_Command()
    ).periodic_advertiser_list_size
    for sid in range(size):
        iut.ut(add(PEER.address_type, PEER, sid))
    iut.ut(add(PEER.address_type, PEER, 0), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR)
    iut.ut(add(OTHER.address_type, OTHER, 0), ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR)
    iut.ut(remove(PEER.address_type, PEER, 0))
    iut.ut(
        remove(PEER.address_type, PEER, 0),
        ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR,
    )
    iut.ut(add(2, PEER, 0), ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR)
    create_sync(iut)
    iut.ut(add(OTHER.address_type, OTHER, 1), ErrorCode.COMMAND_DISALLOWED_ERROR)
    iut.ut(
        hci.HCI_LE_Clear_Periodic_Advertiser_List_Command(),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )


# ---------------------------------------------------------------------------
# Periodic channel map update via ACAD (2.3.4.8)
# ---------------------------------------------------------------------------
def channel_map_acad(channels, instant):
    return bytes(
        advertising_data(
            [
                (
                    AD_CHANNEL_MAP_UPDATE_INDICATION,
                    channels.to_bytes(5, 'little') + instant.to_bytes(2, 'little'),
                )
            ]
        )
    )


def test_acad_channel_map_applies_at_instant(iut):
    """Verify that a Channel Map Update Indication carried in the periodic event's ACAD
    switches the synchronizer's data channels to the new map starting at the indicated
    instant, without missing reports across the switch (Vol 6, Part B, 2.3.4.8, 4.4.5).
    """
    train = Train(iut)
    establish(iut, train)
    drain_periodic(iut)
    instant = (train.counter + 2) & LL_EVENT_COUNTER_MASK
    narrow = 0b11111 << 10
    train.send(b'a', acad=channel_map_acad(narrow, instant))
    train.send(b'b')
    train.run_through()
    train.channel_map = narrow
    train.send(b'c')
    train.run_through()
    assert [r.data for r in iut.events if isinstance(r, PERIODIC_REPORT)] == [
        b'a',
        b'b',
        b'c',
    ]
    assert iut.link.syncs[1].info.channel_map == narrow


@pytest.mark.parametrize(
    'channels,instant_delta,length',
    [(1, 2, 7), (LL_DATA_CHANNEL_MAP_ALL + 1, 2, 7), (3, -1, 7), (3, 2, 6)],
    ids=['one-channel', 'rfu', 'past', 'short'],
)
def test_invalid_acad_channel_map_is_ignored(iut, channels, instant_delta, length):
    """An invalid ACAD channel-map update is ignored (Vol 6, Part B, 2.3.4.8)."""
    train = Train(iut)
    establish(iut, train)
    instant = (train.counter + instant_delta) & LL_EVENT_COUNTER_MASK
    value = (channels.to_bytes(5, 'little') + instant.to_bytes(2, 'little') + b'\0')[
        :length
    ]
    acad = bytes(advertising_data([(AD_CHANNEL_MAP_UPDATE_INDICATION, value)]))
    train.send(b'x', acad=acad)
    train.run_through()
    assert iut.link.syncs[1].channel_map_update is None


def test_malformed_acad_stops_parsing(iut):
    """Malformed ACAD entries are skipped without losing a valid update (Vol 6, Part B,
    2.3.4.8).
    """
    from bscontroller.linklayer.discovery import PeriodicSync

    sync = PeriodicSync(PEER, 3, 100_000, counter=10)
    good = channel_map_acad(3, 20)
    sync.receive_channel_map(bytes([0]) + good)
    assert sync.channel_map_update is None
    sync.receive_channel_map(bytes([40, 1]) + good)
    assert sync.channel_map_update is None
    sync.receive_channel_map(good + good)
    assert sync.channel_map_update == (20, 3)


@pytest.mark.parametrize('counter', [10, LL_EVENT_COUNTER_MASK - 2])
@pytest.mark.parametrize('skip', [1, 4])
def test_acad_instant_applies_across_skipped_events(counter, skip):
    """A channel-map instant applies even when events are skipped over it (Vol 6, Part
    B, 2.3.4.8).
    """
    from bscontroller.linklayer.discovery import PeriodicSync

    info = SyncInfo(9000, 80, LL_DATA_CHANNEL_MAP_ALL, SYNC_AA, SYNC_CRC, counter)
    sync = PeriodicSync(PEER, 3, 100_000, info=info, counter=counter)
    instant = (counter + 3) & LL_EVENT_COUNTER_MASK
    sync.receive_channel_map(channel_map_acad(0b10101, instant))
    sync.counter = (counter + 2) & LL_EVENT_COUNTER_MASK
    sync.apply_channel_map()
    assert sync.info.channel_map == LL_DATA_CHANNEL_MAP_ALL
    sync.counter = (sync.counter + skip) & LL_EVENT_COUNTER_MASK
    sync.apply_channel_map()
    assert sync.info.channel_map == 0b10101 and sync.channel_map_update is None
