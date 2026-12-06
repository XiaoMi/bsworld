# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Independent PAwR Lower Tester: ACAD, XOR-counter hopping and response slots.

The peer uses raw CEAP fields and its own timing arithmetic. It does not import
Controller PAwR state, encoders, timing validation or scheduling functions.
"""

import struct
from contextlib import asynccontextmanager

from bscontroller import hci
from tests.qualification.air_tester import (
    ROLE_LEAD_US,
    follow_auxiliary,
    receive_extended,
)
from tests.qualification.hci_tester import (
    create_sync,
    extended_parameters,
    scan_parameters,
)
from tests.qualification.packets import (
    LOWER_PERIPHERAL_PUBLIC_ADDRESS,
    csa2_channel,
    decode_aux,
    decode_extended,
    ext_pdu,
)
from tests.qualification.periodic import PeriodicTrain

REQUEST = hci.HCI_LE_Periodic_Advertising_Subevent_Data_Request_Event
# The time an IUT may take to synchronize, from the Create Sync command on:
# announcements to take the SyncInfo from, then six events.
ACQUISITION_US = 3_000_000
REPORT = hci.HCI_LE_Periodic_Advertising_Report_V2_Event
RESPONSES = hci.HCI_LE_Periodic_Advertising_Response_Report_Event
ESTABLISHED = hci.HCI_LE_Periodic_Advertising_Sync_Established_V2_Event
SET_DATA = hci.HCI_LE_Set_Periodic_Advertising_Subevent_Data_Command
SET_RESPONSE = hci.HCI_LE_Set_Periodic_Advertising_Response_Data_Command
SET_SUBEVENTS = hci.HCI_LE_Set_Periodic_Sync_Subevent_Command


def parameters(*, handle=0, interval=800, timing=(10, 80, 8, 25), slots=25):
    return hci.HCI_LE_Set_Periodic_Advertising_Parameters_V2_Command(
        handle, interval, interval, 0, *timing, slots
    )


def timing_information(acad):
    offset = 0
    while offset < len(acad):
        size = acad[offset]
        assert size and offset + size < len(acad)
        if acad[offset + 1] == 0x32:
            assert size == 9
            aa, *timing = struct.unpack('<IBBBB', acad[offset + 2 : offset + size + 1])
            return aa, tuple(timing)
        offset += size + 1
    raise AssertionError('no Periodic Advertising Response Timing Information')


async def configure(
    tester,
    *,
    interval=800,
    timing=(10, 80, 8, 25),
    slots=25,
    adi=False,
    own_type=0,
    random_address=None,
    serving=(),
):
    """Configure and enable one PAwR set; keep extended announcements enabled.

    ``serving`` names the roles the Lower Tester serves meanwhile.
    """
    await tester.ut.masks(le=(1 << 64) - 1, serving=serving)
    await tester.ut.command(
        extended_parameters(own_address_type=own_type), serving=serving
    )
    if random_address is not None:
        await tester.ut.command(
            hci.HCI_LE_Set_Advertising_Set_Random_Address_Command(0, random_address),
            serving=serving,
        )
    await tester.ut.command(
        parameters(interval=interval, timing=timing, slots=slots), serving=serving
    )
    await tester.ut.command(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(3 if adi else 1, 0),
        serving=serving,
    )
    await tester.ut.command(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(1, [0], [0], [0]),
        serving=serving,
    )


async def advertiser(tester, **options):
    """Read an actual AUX_ADV_IND and derive all train timing from its fields."""
    await configure(tester, **options)
    for _ in range(options.get('interval', 800) * 1250 // 20_000 + 20):
        _, packet, fields = await receive_extended(tester)
        if 'sync' in fields:
            break
    else:
        raise AssertionError('no representable SyncInfo before the train starts')
    train = PeriodicTrain.from_advertisement(packet, fields)
    train.rsp_aa, train.pawr = timing_information(fields['acad'])
    assert train.rsp_aa != train.access_address
    assert train.pawr == options.get('timing', (10, 80, 8, 25))
    assert train.interval == options.get('interval', 800)
    return train, fields


async def connected_advertiser(session):
    """Read the IUT's actual SyncInfo/ACAD while maintaining its ACL connection."""
    tester, link = session.tester, session.link
    for _ in range(160):
        session.catch_up()
        remaining = link.anchor - tester.radio.now_us - 2000
        packet = (
            await tester.receive(37, duration_us=remaining) if remaining > 500 else None
        )
        if packet is not None and packet.valid_crc:
            fields = decode_extended(packet.pdu)
            if 'aux' in fields:
                _, offset = decode_aux(fields['aux'])
                if packet.start_us + offset + 1500 < link.anchor:
                    _, auxiliary, fields = await follow_auxiliary(
                        tester, packet, fields
                    )
                    if 'sync' in fields:
                        train = PeriodicTrain.from_advertisement(auxiliary, fields)
                        train.rsp_aa, train.pawr = timing_information(fields['acad'])
                        assert train.rsp_aa != train.access_address
                        return train, fields
        await session.step()
    raise AssertionError('no SyncInfo/ACAD announcement between ACL events')


def take_response_data(tester, subevent, slots):
    """Take the Response Reports so far; return the responses of ``subevent``.

    Reports of other subevents come from events the Lower Tester did not
    serve, such as those that passed while the Upper Tester waited: each
    must be a failed reception.
    """
    reports = []
    while (
        report := tester.ut.take(lambda event: isinstance(event, RESPONSES))
    ) is not None:
        assert report.advertising_handle == 0
        if report.subevent == subevent:
            reports.append(report)
        else:
            assert all(
                entry.data_status == 0xFF and not entry.data
                for entry in report.responses
            ), 'response reported in a subevent the Lower Tester did not answer'
    return response_data(reports, subevent, slots)


def response_data(events, subevent, slots):
    """Reassemble complete response fragments and reject reports for other slots."""
    partial, received = {}, {}
    for event in events:
        assert event.advertising_handle == 0 and event.subevent == subevent
        assert event.tx_status == 0
        for entry in event.responses:
            slot = entry.response_slot
            assert slot in slots, 'response reported outside the requested slots'
            if entry.data_status == 0xFF:
                assert not entry.data and slot not in partial
                continue
            assert entry.data_status in (0, 1)
            assert slot not in received, 'response completed more than once'
            partial.setdefault(slot, bytearray()).extend(entry.data)
            if entry.data_status == 0:
                received[slot] = bytes(partial.pop(slot))
    assert not partial, 'response fragments have no final Complete status'
    return received


async def stop_advertising(tester, *, serving=()):
    await tester.ut.command(
        hci.HCI_LE_Set_Extended_Advertising_Enable_Command(0, [], [], []),
        serving=serving,
    )
    await tester.ut.command(
        hci.HCI_LE_Set_Periodic_Advertising_Enable_Command(0, 0), serving=serving
    )
    await tester.ut.command(
        hci.HCI_LE_Clear_Advertising_Sets_Command(), serving=serving
    )


async def receive_indication(tester, train, subevent, *, required=True):
    start = train.anchor + subevent * train.pawr[1] * 1250
    # SyncInfo rounds the anchor down to its offset unit: the subevent
    # starts within one unit after ``start``.
    assert tester.radio.now_us < start + train.offset_unit, (start, tester.radio.now_us)
    packet = await tester.receive(
        csa2_channel(train.counter ^ subevent, train.access_address, train.channel_map),
        start_us=max(start - 1, tester.radio.now_us + 1),
        duration_us=start - tester.radio.now_us + train.offset_unit + 100,
        **train.parameters,
    )
    assert packet is not None or not required, ('no subevent', train.counter, subevent)
    if packet is not None:
        assert packet.valid_crc
        assert start <= packet.start_us <= start + train.offset_unit
    return packet


async def transmit_indication(tester, train, subevent=0, data=b'indication'):
    start = train.anchor + subevent * train.pawr[1] * 1250
    channel = csa2_channel(
        train.counter ^ subevent, train.access_address, train.channel_map
    )
    await tester.transmit(
        channel, ext_pdu(data=data), start_us=start, **train.parameters
    )
    return start, channel


async def scanner(
    tester,
    *,
    timing=(5, 16, 8, 10),
    interval=100,
    acquire=True,
    observe_us=0,
):
    """Announce an independently encoded PAwR train and optionally establish it."""
    # A prior round may have queued failed-reception reports before its
    # Terminate Sync completed; they do not belong to the new acquisition.
    while tester.ut.take(lambda event: isinstance(event, REPORT)) is not None:
        pass
    await tester.ut.masks(le=(1 << 64) - 1)
    await tester.ut.command(hci.HCI_LE_Set_Extended_Scan_Enable_Command(0, 0, 0, 0))
    await tester.ut.command(
        scan_parameters(
            extended=True, scan_types=[0], scan_intervals=[16], scan_windows=[16]
        )
    )
    await tester.ut.command(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 0, 0, 0))
    train = PeriodicTrain(
        tester.radio.now_us + 100_000,
        interval=interval,
        access_address=0x9DDE2508,
        crc_init=0x445566,
        pawr=timing,
        rsp_aa=0x9A328370,
    )
    with train.announcing(tester, address=LOWER_PERIPHERAL_PUBLIC_ADDRESS) as announcer:
        announcement = await tester.ut.event(
            hci.HCI_LE_Extended_Advertising_Report_Event, serving=(announcer,)
        )
    assert any(
        report.address == LOWER_PERIPHERAL_PUBLIC_ADDRESS
        and report.periodic_advertising_interval == interval
        and report.advertising_sid == 3
        for report in announcement.reports
    )
    if observe_us:
        deadline = tester.radio.now_us + observe_us
        while tester.radio.now_us < deadline:
            await train.announce(tester, address=LOWER_PERIPHERAL_PUBLIC_ADDRESS)
            await transmit_indication(tester, train)
            train.next_event()
    train.anchor = max(train.anchor, tester.radio.now_us + 100_000)
    await tester.ut.command(
        create_sync(
            advertising_sid=3,
            advertiser_address_type=LOWER_PERIPHERAL_PUBLIC_ADDRESS.address_type,
            advertiser_address=LOWER_PERIPHERAL_PUBLIC_ADDRESS,
            sync_timeout=1000,
        )
    )

    # The IUT takes the SyncInfo from an announcement at some time after the
    # command, which a scan window then in progress may miss. As a
    # conformance tester does, keep announcing and, to ``acquire``, serve the
    # train until the IUT reports the outcome; without ``acquire``, the IUT
    # fails six events on.
    def established(event):
        return isinstance(event, ESTABLISHED)

    with train.announcing(tester, address=LOWER_PERIPHERAL_PUBLIC_ADDRESS) as announcer:
        if not acquire:
            await tester.serve(
                announcer,
                until=lambda: any(established(event) for event in tester.ut.events),
                within_us=ACQUISITION_US,
            )
            return train, None
        with Indicating(tester, train) as indicating:
            event = await tester.ut.expect(
                established,
                within_us=ACQUISITION_US,
                serving=(announcer, indicating),
            )
    assert event.status == 0 and event.num_subevents == timing[0]
    assert event.advertiser_address == LOWER_PERIPHERAL_PUBLIC_ADDRESS
    report = await tester.ut.event(REPORT)
    assert report.data_status == 0 and report.data == b'indication'
    train.next_free_event(tester)
    return train, event.sync_handle


class Indicating:
    """The Lower Tester's PAwR train while the test waits: each event
    sends ``data`` in ``subevents``, as a conformance tester does. An event that passed
    meanwhile goes unserved. The end of a ``with`` block stops it."""

    def __init__(self, tester, train, data=b'indication', *, subevents=(0,)):
        self.tester, self.train, self.data = tester, train, data
        self.subevents = sorted(subevents)
        tester.keep(self)

    @property
    def keep_us(self):
        return self.train.anchor - ROLE_LEAD_US

    async def keep(self):
        train, tester = self.train, self.tester
        if train.anchor >= tester.radio.now_us + ROLE_LEAD_US:
            for subevent in self.subevents:
                await transmit_indication(tester, train, subevent, self.data)
        train.next_event()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.tester.release(self)


@asynccontextmanager
async def publishing(tester, data, *, slot_start=0, slot_count=10):
    """Have the Upper Tester answer each Subevent Data Request while the
    body runs; yields its ``UtRun``.

    The data is due before the requested subevents, so the Host on the IUT
    supplies ``data[sub]`` for each subevent ``sub`` of ``data`` that a
    request covers, in commands within the 255-octet parameter limit, each
    of which must succeed.
    """
    run = tester.ut.perform(publish, data, slot_start, slot_count)
    await tester.ut.running(run)
    try:
        yield run
    finally:
        await tester.ut.stop(run)


async def publish(ut, data, slot_start, slot_count):
    """The IUT run of ``publishing``: it runs until stopped."""
    while True:
        request = await ut.event_until(
            lambda event: isinstance(event, REQUEST),
            ut.now_us + 3_600_000_000,
            claim=False,
        )
        first, count = request.subevent_start, request.subevent_data_count
        batches, batch, size = [], [], 2
        for sub in sorted(sub for sub in data if first <= sub < first + count):
            if batch and size + 4 + len(data[sub]) > 255:
                batches.append(batch)
                batch, size = [], 2
            batch.append(sub)
            size += 4 + len(data[sub])
        batches += [batch] if batch else []
        for batch in batches:
            await ut.command(
                SET_DATA(
                    0,
                    batch,
                    [slot_start] * len(batch),
                    [slot_count] * len(batch),
                    [data[sub] for sub in batch],
                )
            )


async def respond(tester, handle, subevent, responses, *, indication=None):
    """Have the Upper Tester answer the next report of ``subevent`` at once.

    A response is due one Response Slot Delay after its indication, so the
    Host on the IUT submits, on the report, one Set Periodic Advertising
    Response Data command for that event per ``(slot, data, status)`` of
    ``responses``, each of which must get ``status``. ``indication``
    selects the report by its data. Returns the ``UtRun`` once it runs;
    it gives the report.
    """
    run = tester.ut.perform(answer_report, handle, subevent, responses, indication)
    return await tester.ut.running(run)


async def answer_report(ut, handle, subevent, responses, indication):
    """The IUT run of ``respond``."""
    report = await ut.event(
        lambda event: isinstance(event, REPORT)
        and event.sync_handle == handle
        and event.subevent == subevent
        and (indication is None or event.data == indication),
        claim=False,
    )
    counter = report.periodic_event_counter
    for slot, data, status in responses:
        await ut.command(
            SET_RESPONSE(handle, counter, subevent, subevent, slot, data), status
        )
    return report


async def next_request(tester, *, limit_us=5_000_000):
    """Wait for a new request without imposing the generic 100-ms HCI bound."""
    end = tester.radio.now_us + limit_us
    while tester.radio.now_us < end:
        if event := tester.ut.take(lambda event: isinstance(event, REQUEST)):
            return event
        await tester.wait(10_000)
    raise AssertionError('no Subevent Data Request')
