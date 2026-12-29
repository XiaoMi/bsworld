# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Role lifetimes on one shared radio (Core Vol 6, Part B, 4.4; implementation
ownership rules).

A role context can be released by the Host, or replaced by a callback, while an
RF exchange for it is still in flight. These scenarios pin the rule that a stale
context can never commit a connection, a sync or a report, and that radio
arbitration skips events without corrupting counters or timeouts.

Invariants:
    - A released, disabled, reset or replaced advertiser cannot commit a
      connection from a delayed CONNECT_IND or AUX_CONNECT_REQ.
    - A delayed scan/initiation/sync result cannot complete a newer context, and
      a completion callback cannot act on a context freed during the callback.
    - Radio arbitration yields an event (connection, periodic TX/RX) without
      refreshing timers or desynchronizing event counters.
    - Wire identities (access address, CRC init, hop, window offset) are seeded,
      bounded, unique among live owners and reproducible after reset.

Most tests drive a ``RadioLink`` over the ``air/harness.py`` ScriptedRadio with a
``Recorder`` standing in for the HCI listener, so lifetime ordering is observed as
``on_*`` callbacks rather than HCI events; a few exercise the pure backoff and
resource-manager helpers directly. The on-air role behaviour these races guard
is covered in the other ``air/`` files.
"""

import random
from dataclasses import replace

import pytest

from bscontroller import hci
from bscontroller.address import Address
from bscontroller.errors import ErrorCode
from bscontroller.linklayer import (
    LL_CONN_INTERVAL_UNIT_US,
    LL_DATA_CHANNEL_MAP_ALL,
    LL_EVENT_COUNTER_MASK,
    LL_HOP_INCREMENT_MAX,
    LL_HOP_INCREMENT_MIN,
    LL_PERIODIC_INTERVAL_UNIT_US,
    LL_SCA_500_PPM,
    PDU_ADV_TXADD_MASK,
    PDU_CRC_SIZE,
    PDU_DATA_NESN_MASK,
    PDU_DATA_SN_MASK,
    AdvertisingMode,
    AdvertisingPduType,
    ControlOpcode,
    LlId,
    advertiser,
)
from bscontroller.linklayer.advertising_pdu import ExtendedPdu, SyncInfo
from bscontroller.linklayer.advertising_radio import (
    advertising_request,
    respond_to_aux_request,
)
from bscontroller.linklayer.bitstream import generate_access_address
from bscontroller.linklayer.connection import Connection
from bscontroller.linklayer.discovery import (
    Advertising,
    Initiating,
    PeriodicSync,
    ScanBackoff,
    Scanning,
)
from bscontroller.linklayer.initiating_radio import initiate_extended
from bscontroller.linklayer.link import RadioLink
from bscontroller.linklayer.resource import RadioGrant, RadioResourceManager
from bscontroller.linklayer.results import (
    ConnectionAccepted,
    PeriodicPacketReceived,
    ScanEvent,
    SyncInfoReceived,
)
from bscontroller.linklayer.scanning_radio import receive_scan_event
from bscontroller.linklayer.scheduler import (
    RadioPriority,
    RadioReservation,
    first_radio_gap,
    higher_priority_overlap,
)
from bscontroller.linklayer.state import DataStatus, Role
from bscontroller.linklayer.subrating import SubrateSchedule
from bscontroller.radio.base import PHY_OCTET_BITS, Received
from tests.unit.helpers import PARAMETERS, check_access_address
from tests.unit.linklayer.air.harness import (
    CONNECT_PARAMETERS,
    PEER,
    Air,
    AirHarness,
    adv_ind,
    connect_ind,
    scan_window,
)

SELF = Address('F0:F1:F2:F3:F4:01')
INFO = SyncInfo(9000, 80, LL_DATA_CHANNEL_MAP_ALL, 0x456789AB, 0x123456, 0)


class Recorder:
    """An LL listener without HCI: lifetime ordering is observed directly."""

    local_version = (14, 0, 0)

    def __init__(self):
        self.events = []

    def trace(self, message):
        pass

    def __getattr__(self, name):
        if name.startswith('on_'):
            return lambda *args, **kwargs: self.events.append((name, args))
        raise AttributeError(name)


@pytest.fixture
def link():
    harness = AirHarness()
    result = RadioLink(harness.radio, Recorder())
    result.loop = harness.loop
    yield result
    harness.close()


def run(link, coroutine):
    return link.loop.run_until_complete(coroutine)


def accepted(peer='C0:11:22:33:44:55', **changes):
    values = dict(
        parameters=PARAMETERS,
        peer=Address(peer),
        role=Role.PERIPHERAL,
        end_us=500,
        self_address=SELF,
        csa2=True,
    )
    return ConnectionAccepted(**(values | changes))


# ---------------------------------------------------------------------------
# Connection commit ownership
# ---------------------------------------------------------------------------
def test_commit_stops_advertiser_and_assigns_handles(link):
    """Committing a connection stops its advertiser and allocates a handle (Vol 6, Part
    B, 4.4.2).
    """
    item = Advertising(SELF, handle=4, enabled=True, events=7)
    link.roles.advertising.publish(item)
    first = link.roles.accepted(accepted(advertiser=item))
    assert first.handle == 1 and not item.enabled
    assert (first.advertising_handle, first.advertising_events) == (4, 7)
    assert link.listener.events == [('on_connected', (first,))]
    second = link.roles.accepted(accepted('C0:11:22:33:44:66'))
    assert second.handle == 2
    del link.connections[first.handle]
    assert link.roles.connections.allocate_handle() == 1


@pytest.mark.parametrize('action', ['disabled', 'removed'])
def test_released_advertiser_cannot_commit(link, action):
    """A released advertiser cannot commit a connection (Vol 6, Part B, 4.4.2)."""
    item = Advertising(SELF, handle=4, enabled=True)
    link.roles.advertising.publish(item)
    if action == 'disabled':
        item.enabled = False
    else:
        link.roles.advertising.remove(4)
    assert link.roles.accepted(accepted(advertiser=item)) is None
    assert not link.connections and not link.listener.events


def test_delayed_result_cannot_complete_newer_initiation(link):
    """A delayed accept cannot complete a newer initiation context (Vol 6, Part B,
    4.4.4).
    """
    original = Initiating(SELF, PEER, 20, 10, PARAMETERS, 0)
    current = replace(original, start_us=100)
    link.roles.scanning.start_initiating(current)
    delayed = accepted(role=Role.CENTRAL, initiator=original)
    assert link.roles.accepted(delayed) is None
    assert link.roles.scanning.initiating is current
    assert link.roles.accepted(replace(delayed, initiator=current))
    assert link.roles.scanning.initiating is None


def test_old_window_packet_cannot_start_new_initiation(link):
    """Verify that an advertisement received during an initiation that is cancelled and
    replaced mid-receive does not create a connection for the old context nor transmit,
    leaving the new initiation current (Vol 6, Part B, 4.4.4).
    """
    original = Initiating(SELF, PEER, 20_000, 10_000, PARAMETERS, 0)
    current = replace(original, start_us=100)
    scanning = link.roles.scanning
    scanning.start_initiating(original)
    packet = Received(adv_ind(), -40, 100, 200, True)

    async def receive(channel, until_us, **_):
        scanning.cancel_initiating()
        scanning.start_initiating(current)
        link.radio.now_us = packet.end_us
        return packet

    link.radio.receive = receive
    run(link, scan_window(link, original, 1000))
    assert scanning.initiating is current
    assert not link.connections and not link.radio.sent


def test_old_connection_cannot_release_reused_handle(link):
    """A stale connection cannot release a handle reused by a new one (Vol 6, Part B,
    4.4).
    """
    manager = link.roles.connections
    old = link.roles.accepted(accepted())
    assert manager.release(old)
    current = link.roles.accepted(accepted('C0:11:22:33:44:66'))
    assert old.handle == current.handle
    assert not manager.release(old)
    assert manager.contexts[current.handle] is current


@pytest.mark.parametrize(
    'llid,payload',
    [
        (LlId.START, b'abc'),
        (
            LlId.CONTROL,
            bytes(
                (
                    ControlOpcode.LL_TERMINATE_IND,
                    ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR,
                )
            ),
        ),
    ],
    ids=['ACL', 'LL_TERMINATE_IND'],
)
@pytest.mark.parametrize('reuse', [False, True])
@pytest.mark.parametrize('role', [Role.CENTRAL, Role.PERIPHERAL])
def test_reset_discards_in_flight_acl_receive(iut, role, llid, payload, reuse):
    """An RX started before HCI Reset cannot deliver data, disconnect or send an ACK."""
    connections = iut.link.roles.connections
    old = iut.link.roles.accepted(accepted(role=role))
    iut.lt_tx(
        bytes((LlId.CONTINUATION, 0)), access_address=old.parameters.access_address
    )
    iut.run_until(old.anchor_us + 5000)
    assert old.established
    pdu = bytes((llid | PDU_DATA_NESN_MASK | PDU_DATA_SN_MASK, len(payload))) + payload
    iut.lt_tx(pdu, access_address=old.parameters.access_address)
    with iut.pause_radio(iut.link.advance_to_us(old.anchor_us + 5000), 'receive'):
        iut.ut(hci.HCI_Reset_Command())
        iut.ut(hci.HCI_Set_Event_Mask_Command(b'\xff' * 8))
        iut.ut(hci.HCI_LE_Set_Event_Mask_Command(b'\xff' * 8))
        if reuse:
            current = iut.link.roles.accepted(
                accepted('C0:11:22:33:44:66', end_us=iut.now_us + 20000)
            )
            assert current.handle == old.handle
        iut.events.clear()
        iut.lt_rx_all()
    assert not iut.radio.script and iut.radio.delivered[-1].pdu != pdu
    iut.ut_rx_q_is_empty()
    iut.lt_rx_q_is_empty()
    assert connections.contexts == ({current.handle: current} if reuse else {})


@pytest.mark.parametrize('extended', [False, True])
def test_duplicate_connect_request_from_existing_peer_is_ignored(link, extended):
    """Verify that a CONNECT_IND (legacy or extended) from a peer that is already
    connected does not create a second connection, keeps the advertiser enabled, and
    neither raises an event nor transmits (Vol 6, Part B, 4.4.2.4, 4.4.2.7).
    """
    existing = link.roles.accepted(accepted(str(PEER)))
    link.listener.events.clear()
    item = Advertising(
        SELF,
        handle=0,
        enabled=True,
        extended=extended,
        mode=AdvertisingMode.CONNECTABLE,
        pdu_type=AdvertisingPduType.ADV_IND,
    )
    link.roles.advertising.publish(item)
    packet = Received(connect_ind(PEER, SELF), -40, 100, 500, True)
    result = run(
        link,
        respond_to_aux_request(link.roles.advertising, item, 0, packet)
        if extended
        else advertising_request(link.roles.advertising, item, 37, packet),
    )
    assert not result and link.connections == {existing.handle: existing}
    assert item.enabled and not link.listener.events and not link.radio.sent


def test_aux_connect_without_radio_room_is_not_attempted(link):
    """An AUX_CONNECT_REQ is not sent without radio room (Vol 6, Part B, 4.4.4.2)."""
    link.roles.scanning.start_initiating(Initiating(SELF, PEER, 20, 10, PARAMETERS, 0))
    link.resource.grant = RadioGrant(link.radio.now_us + 10)
    aux = ExtendedPdu(
        mode=AdvertisingMode.CONNECTABLE, address=bytes(PEER), random_address=True
    )
    packet = Received(aux.encode(), -40, 1, 300, True)
    run(link, initiate_extended(link, link.initiating, 12, packet, PEER))
    assert not link.radio.sent


# ---------------------------------------------------------------------------
# Advertising lifetime
# ---------------------------------------------------------------------------
def test_event_limit_ends_advertising_but_not_periodic_train(link):
    """Verify that when an advertiser reaches its max-events limit the legacy/extended
    advertising ends with Limit Reached while an associated periodic train keeps running
    and is still scheduled (Vol 6, Part B, 4.4.2.6, 4.4.2.12).
    """
    item = Advertising(
        SELF,
        handle=1,
        enabled=True,
        events=3,
        max_events=3,
        periodic_enabled=True,
        periodic_interval=80,
        periodic_next_us=10_000,
    )
    link.roles.advertising.publish(item)
    link.roles.advertising.update()
    operations = link.roles.advertising.prepare()
    assert [operation.priority for operation in operations] == [
        RadioPriority.PERIODIC_TX
    ]
    assert link.listener.events == [
        (
            'on_advertising_ended',
            (item, ErrorCode.LIMIT_REACHED_ERROR),
        )
    ]
    link.roles.advertising.update()
    assert len(link.listener.events) == 1 and item.periodic_enabled


@pytest.mark.parametrize('action', ['reset', 'remove'])
def test_completion_callback_cannot_prepare_released_context(link, action):
    """Verify that when the on_advertising_ended callback resets the link or removes the
    sibling advertiser, that sibling is not prepared and a later expire for it raises no
    further callback (Vol 6, Part B, 4.4.2).
    """
    manager = link.roles.advertising
    first = Advertising(SELF, handle=1, enabled=True, deadline_us=10)
    second = replace(first, handle=2, periodic_enabled=True, periodic_interval=80)
    manager.publish(first)
    manager.publish(second)
    link.radio.now_us = 10
    seen = []

    def ended(item, status):
        seen.append(item.handle)
        if action == 'reset':
            link.reset()
        else:
            manager.remove(2)

    link.listener.on_advertising_ended = ended
    manager.update()
    assert not manager.prepare()
    assert seen == [first.handle]
    manager.expire(second, ErrorCode.ADVERTISING_TIMEOUT_ERROR)
    assert seen == [first.handle]


def test_queued_radio_work_cannot_transmit_after_advertising_handle_reuse(link):
    """Primary and periodic work keep the identity of the set that queued them."""
    manager = link.roles.advertising
    original = Advertising(
        SELF,
        handle=3,
        enabled=True,
        periodic_enabled=True,
        periodic_interval=80,
        periodic_next_us=100_000,
    )
    manager.publish(original)
    primary, periodic = manager.prepare()
    assert (primary.owner, periodic.owner) == (original, original)

    replacement = replace(original)
    manager.remove(original.handle)
    manager.publish(replacement)
    for operation in (primary, periodic):
        run(link, operation.run())

    assert not link.radio.sent
    assert manager.current(replacement)
    assert original.events == original.periodic_counter == 0


def test_advertising_event_waits_for_a_free_radio_gap(link):
    """An advertising event defers when the radio is reserved (Vol 6, Part B, 4.4.2)."""
    item = Advertising(SELF, handle=0, enabled=True, interval_us=100_000)
    link.roles.advertising.publish(item)
    link.roles.reservations = lambda exclude=None: [
        RadioReservation(link.radio.now_us + 1, 5_000, 20_000)
    ]
    run(link, link.roles.advertising.run(item))
    assert not link.radio.sent and item.next_us > link.radio.now_us
    assert item.events == 0


@pytest.mark.parametrize('recurring', [True, False], ids=['no-gap', 'one-shot-only'])
def test_reservations_do_not_extend_advertising_search(link, monkeypatch, recurring):
    """Use one advertising interval even with long periodic reservations."""
    item = Advertising(
        SELF,
        handle=0,
        enabled=True,
        interval_us=100_000,
        pdu_type=AdvertisingPduType.ADV_IND,
        data=bytearray(31),
        scan_response=bytearray(31),
    )
    manager = link.roles.advertising
    manager.publish(item)
    start = link.radio.earliest_start_us(37, item.primary_phy, transmit=True)
    one_shot = RadioReservation(start, 80, priority=RadioPriority.PERIODIC_RX)
    reservations = [one_shot]
    if recurring:
        reservations.extend(
            (
                RadioReservation(start, 6_000, 7_500),
                RadioReservation(start, 80, 41_000_000_000, RadioPriority.PERIODIC_RX),
            )
        )
    link.roles.reservations = lambda exclude=None: reservations

    def bounded_gap(reserved, start_us, duration_us, latest_us):
        # Check the bound before running the search so a regression fails promptly.
        assert latest_us - start_us == item.interval_us
        return first_radio_gap(reserved, start_us, duration_us, latest_us)

    monkeypatch.setattr(advertiser, 'first_radio_gap', bounded_gap)
    run(link, manager.run(item))
    assert not link.radio.sent and item.events == 0
    if recurring:
        assert item.next_us == start + item.interval_us
    else:
        assert item.next_us == one_shot.start_us + one_shot.duration_us
        run(link, link.radio.advance_toward_us(item.next_us - 1))
        run(link, manager.run(item))
        assert item.events == 1
        assert link.radio.sent[0].start_us == one_shot.start_us + one_shot.duration_us


# ---------------------------------------------------------------------------
# Scanning lifetime
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('period_us', [0, 100])
def test_scan_duration_timeout_vs_period(link, period_us):
    """A scan deadline restarts with a period but times out without one (Vol 6, Part B,
    4.4.3; Vol 4, Part E, 7.8.65).
    """
    manager = link.roles.scanning
    manager.start(Scanning(SELF, 20, 10), SELF, 10, period_us)
    scan = manager.active
    link.radio.now_us = 10
    run(link, scan_window(link, scan, 20))
    if period_us:
        assert manager.active is scan
        assert (scan.start_us, scan.deadline_us) == (100, 110)
        assert link.listener.events == [('on_scan_period', ())]
    else:
        assert manager.active is None
        assert link.listener.events == [('on_scan_timeout', ())]


def test_idle_scan_event_only_advances_time(link):
    """An idle scan event only advances the clock (Vol 6, Part B, 4.4.3)."""
    run(link, receive_scan_event(link, ScanEvent(500)))
    assert link.radio.now_us == 500 and not link.radio.listens


def test_backoff_halves_after_two_successes():
    """The scan backoff upper limit halves after two consecutive successes (Vol 6, Part
    B, 4.4.3.3).
    """
    backoff = ScanBackoff(upper_limit=8)
    generator = random.Random(0)
    backoff.complete(True, generator)
    assert backoff.upper_limit == 8
    backoff.complete(True, generator)
    assert backoff.upper_limit == 4 and backoff.successes == 0
    for _ in range(20):
        backoff.complete(True, generator)
    assert backoff.upper_limit == backoff.count == 1


def test_backoff_saturates_at_256_and_streaks_reset():
    """The scan backoff saturates at 256 and resets streaks on a mixed outcome (Vol 6,
    Part B, 4.4.3.3).
    """
    backoff = ScanBackoff()
    generator = random.Random(0)
    for _ in range(20):
        backoff.complete(False, generator)
    assert backoff.upper_limit == 256 and 1 <= backoff.count <= 256
    backoff.complete(True, generator)
    backoff.complete(False, generator)
    assert backoff.successes == 0 and backoff.failures == 1


# ---------------------------------------------------------------------------
# Synchronization lifetime
# ---------------------------------------------------------------------------
def test_syncinfo_acquires_and_first_packet_establishes(link):
    """Verify that SyncInfo from the wrong advertiser is ignored, SyncInfo from the
    target seeds the pending sync's anchor and counter, and the first received periodic
    packet establishes the sync and raises on_sync_established (Vol 6, Part B, 4.4.5).
    """
    sync = PeriodicSync(PEER, 2, 100_000, 100_000)
    manager = link.roles.synchronization
    manager.start(sync)
    info = replace(INFO, event_counter=4)
    packet = Received(b'', -40, 100, 200, True)
    manager.acquired(SyncInfoReceived(Address('C0:11:22:33:44:66'), 2, info, packet))
    assert sync.info is None
    manager.acquired(SyncInfoReceived(PEER, 2, info, packet))
    assert manager.pending is sync and (sync.next_us, sync.counter) == (9100, 4)
    assert not link.listener.events
    periodic = Received(b'', -40, 9200, 9300, True)
    result = PeriodicPacketReceived(sync, periodic, ExtendedPdu())
    assert manager.received(result) and manager.received(result)
    assert (sync.next_us, sync.deadline_us) == (9200, 109300)
    assert manager.active[sync.handle] is sync and manager.pending is None
    assert [name for name, _ in link.listener.events] == ['on_sync_established']


def test_syncinfo_for_already_synchronized_train_is_ignored(link):
    """SyncInfo for an already-synchronized train is ignored (Vol 6, Part B, 4.4.5)."""
    manager = link.roles.synchronization
    manager.active[1] = PeriodicSync(PEER, 2, 100_000, established=True, handle=1)
    sync = PeriodicSync(PEER, 2, 100_000, use_list=True)
    link.periodic_advertiser_list.add((PEER, 2))
    manager.start(sync)
    manager.acquired(SyncInfoReceived(PEER, 2, INFO, Received(b'', -40, 1, 2, True)))
    assert sync.info is None


def test_delayed_result_cannot_revive_cancelled_acquisition(link):
    """A delayed packet cannot revive a cancelled, replaced acquisition (Vol 6, Part B,
    4.4.5).
    """
    manager = link.roles.synchronization
    original = PeriodicSync(PEER, 2, 100_000, 100_000)
    manager.start(original)
    manager.cancel()
    current = replace(original)
    manager.start(current)
    result = PeriodicPacketReceived(
        original, Received(b'', -40, 1, 2, True), ExtendedPdu()
    )
    assert not manager.received(result)
    assert manager.pending is current and not manager.active


def test_removed_sync_cannot_publish_later_fragments(link):
    """A sync removed mid-report publishes no later fragments (Vol 6, Part B, 4.4.5)."""
    manager = link.roles.synchronization
    sync = PeriodicSync(PEER, 2, 100_000, 100_000, established=True, handle=1)
    manager.active[1] = sync
    seen = []

    def report(item, data, rssi, tx_power, status, *, counter, subevent):
        seen.append(data)
        manager.terminate(item.handle)

    link.listener.on_periodic_report = report
    manager.report(sync, b'first', -40, None, DataStatus.INCOMPLETE)
    manager.report(sync, b'stale', -40, None, DataStatus.COMPLETE)
    assert seen == [b'first']


def test_expiry_without_radio_receive(link):
    """Expiry fails a pending sync and loses an established one (Vol 6, Part
    B, 4.4.5).
    """
    manager = link.roles.synchronization
    pending = PeriodicSync(PEER, 2, 100_000, 20, info=INFO, handle=1)
    manager.pending = pending
    manager.active[2] = replace(pending, established=True, handle=2)
    link.radio.now_us = 20
    manager.expire()
    assert manager.pending is None and not manager.active
    assert [name for name, _ in link.listener.events] == [
        'on_sync_established',
        'on_sync_lost',
    ]


@pytest.mark.parametrize('winner', ['connection', 'periodic_tx'])
def test_periodic_rx_yields_without_refreshing_timeout(link, winner):
    """Verify that when a connection anchor or a periodic TX collides with a periodic
    RX, the RX yields: it does not listen, advances its event counter and next time by
    (skip + 1) intervals, and does not refresh its last-reception time or deadline (Vol
    6, Part B, 4.4.5).
    """
    link.radio.now_us = 9999
    sync = PeriodicSync(
        PEER,
        1,
        100_000,
        100_000,
        skip=2,
        info=replace(INFO, offset_us=0, interval=40),
        next_us=10_000,
        counter=LL_EVENT_COUNTER_MASK - 1,
        established=True,
    )
    link.syncs[sync.handle] = sync
    if winner == 'connection':
        connection = Connection(link, PARAMETERS, PEER, Role.CENTRAL, 0)
        connection.anchor_us = 10_100
        connection.established = True
        link.connections[connection.handle] = connection
    else:
        link.roles.advertising.publish(
            Advertising(
                PEER,
                handle=0,
                periodic_enabled=True,
                periodic_next_us=10_100,
                periodic_interval=40,
            )
        )
    run(link, link.roles.synchronization.run_periodic(sync))
    assert link.radio.now_us == 9999 and not link.radio.listens
    assert sync.next_us == 10_000 + 3 * 40 * LL_PERIODIC_INTERVAL_UNIT_US
    assert sync.counter == 1
    assert sync.last_rx_us == 0 and sync.deadline_us == 100_000


def test_periodic_rx_of_non_periodic_pdu_is_ignored(link):
    """A non-periodic PDU on the sync window is ignored (Vol 6, Part B, 4.4.5)."""
    sync = PeriodicSync(
        PEER, 1, 100_000, 100_000, info=INFO, next_us=100, established=True, handle=1
    )
    link.syncs[1] = sync
    link.radio.script.append(
        Air(ExtendedPdu(mode=AdvertisingMode.CONNECTABLE).encode(), at=100)
    )
    run(link, link.roles.synchronization.run_periodic(sync))
    assert not link.listener.events and sync.last_rx_us == 0


def test_periodic_tx_yields_and_skips_counter(link):
    """Verify that when a connection anchor collides with a periodic TX event the train
    yields: it transmits nothing but still advances its next time by one interval and
    wraps its event counter (Vol 6, Part B, 4.4.2.12).
    """
    connection = Connection(link, PARAMETERS, PEER, Role.CENTRAL, 0)
    connection.anchor_us = 10_100
    connection.established = True
    link.connections[connection.handle] = connection
    link.radio.now_us = 9999
    item = Advertising(
        SELF,
        handle=0,
        periodic_enabled=True,
        periodic_next_us=10_000,
        periodic_interval=160,
        periodic_counter=LL_EVENT_COUNTER_MASK,
        periodic_data=bytes(200),
    )
    link.roles.advertising.publish(item)
    run(link, link.roles.advertising.run_periodic(item))
    assert not link.radio.sent
    assert item.periodic_next_us == 10_000 + 160 * LL_PERIODIC_INTERVAL_UNIT_US
    assert item.periodic_counter == 0


# ---------------------------------------------------------------------------
# Wire identities and seeded randomness
# ---------------------------------------------------------------------------
def test_new_connection_window_avoids_existing_acl(link):
    """A new connection's window and access address avoid an existing ACL (Vol 6, Part
    B, 4.5.1, 4.5.3).
    """
    connection = Connection(link, PARAMETERS, PEER, Role.PERIPHERAL, 0)
    connection.established = True
    link.connections[connection.handle] = connection
    parameters = link.connection_parameters(PARAMETERS, 0, connection.anchor_us)
    assert parameters.window_offset > 0
    assert parameters.access_address != PARAMETERS.access_address


def test_connection_wire_parameters_are_seeded_and_bounded(link):
    """Connection wire parameters are bounded, varied and reproducible (Vol 6, Part B,
    2.3.3.1, 4.5.3).
    """
    state = link.random.getstate()
    values = [link.connection_parameters(PARAMETERS, 0, 1250) for _ in range(100)]
    for parameters in values:
        check_access_address(parameters.access_address)
        assert 0 <= parameters.crc_init < 1 << (PDU_CRC_SIZE * PHY_OCTET_BITS)
        assert LL_HOP_INCREMENT_MIN <= parameters.hop <= LL_HOP_INCREMENT_MAX
    assert len({parameters.crc_init for parameters in values}) > 1
    link.random.setstate(state)
    assert values == [link.connection_parameters(PARAMETERS, 0, 1250) for _ in values]


def test_no_connection_window_when_radio_is_full(link):
    """No connection window is produced when the radio is fully reserved (Vol 6, Part B,
    4.5.1).
    """
    link.roles.reservations = lambda exclude=None: [RadioReservation(0, 10**9, 10**9)]
    assert link.connection_parameters(PARAMETERS, 0, 1250) is None


def test_access_address_allocation_excludes_live_owners(link, monkeypatch):
    """Access-address allocation skips values used by live owners (Vol 6, Part B,
    2.1.2).
    """
    connection = Connection(link, PARAMETERS, PEER, Role.CENTRAL, 0)
    link.connections[connection.handle] = connection
    periodic = Advertising(
        PEER, handle=0, periodic_enabled=True, periodic_aa=0x456789AB
    )
    link.roles.advertising.publish(periodic)
    candidates = iter([PARAMETERS.access_address, periodic.periodic_aa, 0x12345678])
    monkeypatch.setattr(link.random, 'getrandbits', lambda width: next(candidates))
    assert link.new_access_address() == 0x12345678
    periodic.periodic_enabled = False
    candidates = iter([periodic.periodic_aa])
    assert link.new_access_address() == periodic.periodic_aa


@pytest.mark.parametrize(
    'rejected',
    [0x8E89BED7, 0x8E89BED6, 0x00000000, 0x0F0F0F0F],
    ids=['adv-aa', 'one-bit', 'run', 'pattern'],
)
def test_access_address_generator_rejects_invalid_patterns(rejected):
    """The access-address generator rejects invalid bit patterns (Vol 6, Part
    B, 2.1.2).
    """
    values = iter([rejected, 0x9A328370])
    generator = type('G', (), {'getrandbits': lambda self, width: next(values)})()
    assert generate_access_address(generator, set()) == 0x9A328370


def test_advertising_delay_seed_is_per_controller_and_reset_repeats():
    """The advDelay seed is per-controller and reproducible after reset (Vol 6, Part B,
    4.4.2.2.1).
    """
    sequences = []
    for address in ('F0:F1:F2:F3:F4:01', 'F0:F1:F2:F3:F4:02'):
        harness = AirHarness(Address(address))
        link = harness.link
        sequence = [link.random.randint(0, 10_000) for _ in range(10)]
        link.reset()
        assert [link.random.randint(0, 10_000) for _ in range(10)] == sequence
        sequences.append(sequence)
        harness.close()
    assert sequences[0] != sequences[1]


def test_radio_admission_needs_only_clock_and_windows():
    """Radio admission depends only on the clock, windows and the claiming owner (Vol 6,
    Part B, implementation resource arbitration).
    """
    owner = object()
    reservations = [RadioReservation(30, 10, 100, RadioPriority.CONNECTION)]
    resource = RadioResourceManager(
        lambda: 10, lambda exclude: [] if exclude is owner else reservations
    )
    assert resource.admit(owner, 30, 40, RadioPriority.PERIODIC_RX)
    assert not resource.admit(object(), 30, 40, RadioPriority.PERIODIC_RX)
    assert not resource.admit(owner, 30, 40, RadioPriority.PERIODIC_RX, earliest_us=31)
    with pytest.raises(RuntimeError), resource.claim() as grant:
        assert grant.deadline_us == 30
        raise RuntimeError('event aborted')
    assert resource.grant.deadline_us is None


def test_one_shot_inside_protected_exchange_has_no_following_deadline():
    """A low-priority one-shot yields to the protected exchange once."""
    response = RadioReservation(10, 5, priority=RadioPriority.PERIODIC_RX)
    reservations = [response]
    resource = RadioResourceManager(lambda: 0, lambda _: reservations)
    protected = RadioReservation(8, 15, 40, RadioPriority.CONNECTION)

    assert resource.radio_limit() == 10
    assert resource.radio_limit(protected=protected) is None

    reservations.append(RadioReservation(28, 5, 40, RadioPriority.PERIODIC_RX))
    assert resource.radio_limit(protected=protected) == 28


def test_acl_reservation_detects_overlap_at_a_drifted_anchor(link):
    """Keep the slot reserved when the test clock shifts the next ACL anchor."""
    link.sleep_clock_accuracy = LL_SCA_500_PPM
    connection = Connection(
        link, replace(PARAMETERS, interval=3200), PEER, Role.CENTRAL, 0
    )
    connection.established = True
    link.connections[connection.handle] = connection
    (reservation,) = link.resource.reservations()

    connection.step_event()
    (actual,) = link.resource.reservations()
    assert actual.start_us - reservation.start_us == 4_001_000
    end = actual.start_us + actual.duration_us
    start = end - 300
    assert reservation.window_after(start) == (actual.start_us, end)
    assert higher_priority_overlap([reservation], start, end, RadioPriority.PERIODIC_TX)
    assert first_radio_gap([reservation], start, 300, end) == end


def test_acl_reservation_projects_full_intervals_with_fractional_drift(link):
    """Project from the current fractional phase and carry it across future events."""
    link.sleep_clock_accuracy = LL_SCA_500_PPM
    connection = Connection(
        link, replace(PARAMETERS, interval=6), PEER, Role.CENTRAL, 0
    )
    connection.established = True
    link.connections[connection.handle] = connection
    connection.step_event()
    (reservation,) = link.resource.reservations()

    # Each 7.5-ms interval gains 1.875 us. The first step left 0.875 us.
    for event, drift in enumerate((2, 4, 6, 8, 10, 12, 14, 15), start=1):
        connection.step_event()
        (actual,) = link.resource.reservations()
        expected = reservation.start_us + event * 7_500 + drift
        assert actual.start_us == expected
        window = (expected, expected + reservation.duration_us)
        assert reservation.window_after(expected - 1) == window
        assert reservation.window_after(expected) == window


@pytest.mark.parametrize('update_window', (False, True))
def test_subrated_peripheral_reservation_covers_late_reply(link, update_window):
    """Protect a Peripheral's widened receive window and response from periodic TX."""
    link.sleep_clock_accuracy = LL_SCA_500_PPM
    parameters = replace(
        PARAMETERS,
        interval=8,
        latency=0,
        sca=LL_SCA_500_PPM,
        timeout=3200,
        window_size=2,
    )
    connection = Connection(link, parameters, PEER, Role.PERIPHERAL, 0)
    connection.established = True
    connection.update_window = update_window
    connection.last_rx_us = connection.anchor_us
    factor = 400
    connection.controls.subrating.schedule = SubrateSchedule(factor=factor)
    link.connections[connection.handle] = connection
    interval = parameters.interval * LL_CONN_INTERVAL_UNIT_US
    anchor = connection.anchor_us + factor * interval
    connection.step_event()

    widening = connection.receive_widening_at(anchor)
    latest_rx = anchor + widening + connection.receive_window_us - 1
    (reservation,) = link.resource.reservations()
    link.radio.script.append(
        Air(
            bytes((LlId.CONTINUATION, 0)),
            at=latest_rx,
            access_address=parameters.access_address,
        )
    )
    run(link, link.advance_to_us(latest_rx))
    (reply,) = link.radio.sent
    assert reply.access_address == parameters.access_address
    assert higher_priority_overlap(
        [reservation], latest_rx, reply.end_us, RadioPriority.PERIODIC_TX
    )
    assert reservation.start_us + reservation.duration_us >= reply.end_us


def test_colliding_acl_anchors_share_the_radio(link):
    """Verify that two established connections whose anchors collide each still get
    connection events over time, with the service roughly balanced between them (Vol 6,
    Part B, 4.5, resource arbitration).
    """
    first = Connection(link, PARAMETERS, PEER, Role.CENTRAL, 0)
    first.established = True
    link.connections[first.handle] = first
    second = Connection(
        link,
        replace(PARAMETERS, access_address=PARAMETERS.access_address ^ 1),
        Address('C0:11:22:33:44:66'),
        Role.CENTRAL,
        0,
    )
    second.established = True
    link.connections[second.handle] = second
    run(link, link.advance_to_us(first.anchor_us + 5 * PARAMETERS.interval * 1250))
    counts = [
        sum(
            packet.access_address == value.parameters.access_address
            for packet in link.radio.sent
        )
        for value in (first, second)
    ]
    assert min(counts) >= 2 and max(counts) - min(counts) <= 1


def test_txadd_identity_is_part_of_connect_peer(link):
    """Verify that the initiator's address type from the CONNECT_IND TxAdd bit is
    carried into the committed connection's peer, so a public-typed initiator yields a
    public peer, and that the request's LLData interval is applied (Vol 6, Part B,
    2.3.3.1, 4.4.2.4).
    """
    item = Advertising(
        SELF, handle=0, enabled=True, pdu_type=AdvertisingPduType.ADV_IND
    )
    link.roles.advertising.publish(item)
    public = Address(bytes(PEER), 0)
    pdu = bytearray(connect_ind(PEER, SELF))
    pdu[0] &= ~PDU_ADV_TXADD_MASK

    run(
        link,
        advertising_request(
            link.roles.advertising, item, 37, Received(bytes(pdu), -40, 1, 400, True)
        ),
    )
    (connection,) = link.connections.values()
    assert connection.peer == public
    assert CONNECT_PARAMETERS.interval == connection.parameters.interval


def test_periodic_enable_without_free_phase_keeps_nominal_anchor(link):
    """Enabling a periodic train with no free phase keeps the nominal anchor (Vol 6,
    Part B, 4.4.2.12).
    """
    item = Advertising(SELF, handle=0, extended=True, periodic_interval=80)
    link.roles.advertising.publish(item)
    link.roles.reservations = lambda exclude=None: [RadioReservation(0, 10**9, 10**9)]
    link.radio.now_us = 1000
    link.roles.advertising.set_periodic_enabled(item, True)
    assert item.periodic_enabled
    assert item.periodic_next_us == 1000 + 80 * LL_PERIODIC_INTERVAL_UNIT_US
    check_access_address(item.periodic_aa)
    # Re-enabling an enabled train changes nothing.
    anchor = item.periodic_next_us
    link.roles.advertising.set_periodic_enabled(item, True)
    assert item.periodic_next_us == anchor
