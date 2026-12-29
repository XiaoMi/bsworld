# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Independent periodic advertiser/observer derived from the on-air SyncInfo."""

import struct
from collections import deque
from dataclasses import dataclass, field

from bscontroller import hci
from bscontroller.linklayer import (
    LL_DATA_CHANNEL_MAP_ALL,
    LL_EVENT_COUNTER_MASK,
    LL_MAFS_US,
    LL_PERIODIC_INTERVAL_UNIT_US,
    PDU_ADV_ADI_DID_BITS,
    PDU_ADV_EXT_HEADER_LENGTH_BITS,
    PDU_ADV_EXT_PAYLOAD_SIZE_MAX,
    PDU_ADV_OFFSET_UNIT_30_US,
    PDU_ADV_SYNC_INFO_SIZE,
    PDU_ADV_TYPE_MASK,
    PDU_HEADER_SIZE,
    AdvertisingMode,
    AdvertisingPduType,
)
from bscontroller.radio.base import Phy
from tests.hci_commands import PEER_ADDRESS
from tests.qualification.air_tester import ROLE_LEAD_US, Advertiser, Role, chain
from tests.qualification.hci_commands import scan_parameters
from tests.qualification.packets import (
    LOWER_PERIPHERAL_PUBLIC_ADDRESS,
    LinkParameters,
    SyncInfo,
    airtime_us,
    aux_pointer,
    csa2_channel,
    decode_extended,
    encode_sync_info,
    ext_pdu,
)

# Selected preparation gap when a periodic PDU displaced an announcement.
ANNOUNCEMENT_GUARD_US = 100
# The ACAD Periodic Advertising Response Timing Information AD structure.
PAWR_ACAD_SIZE = 10

PERIODIC_REPORTS = (
    hci.HCI_LE_Periodic_Advertising_Report_Event,
    hci.HCI_LE_Periodic_Advertising_Report_V2_Event,
)
DATA_COMPLETE = hci.HCI_LE_Extended_Advertising_Report_Event.DATA_COMPLETE
DATA_INCOMPLETE_MORE_TO_COME = (
    hci.HCI_LE_Extended_Advertising_Report_Event.DATA_INCOMPLETE_MORE_TO_COME
)


@dataclass
class PeriodicTrain:
    anchor: int
    interval: int = 80
    counter: int = 0
    access_address: int = LinkParameters.access_address
    crc_init: int = LinkParameters.crc_init
    channel_map: int = LL_DATA_CHANNEL_MAP_ALL
    phy: Phy = Phy.LE_1M
    offset_unit: int = PDU_ADV_OFFSET_UNIT_30_US
    # ADI (SID << 12 | DID) of the last AUX_SYNC_IND that receive() accepted.
    received_adi: int | None = None
    # Independent PAwR timing: NumSubevents, SI, RSD and RSS; RspAA follows
    # SyncInfo in LL_PERIODIC_SYNC_WR_IND and in the ACAD AD structure 0x32.
    pawr: tuple[int, int, int, int] | None = None
    rsp_aa: int = 0x9A328370

    @classmethod
    def from_advertisement(cls, packet, fields):
        info = SyncInfo.decode(fields['sync'])
        return cls(
            packet.start_us + info.delay_us,
            info.interval,
            info.counter,
            info.access_address,
            info.crc_init,
            info.channel_map,
            packet.phy,
            info.unit_us,
        )

    @property
    def channel(self):
        return csa2_channel(self.counter, self.access_address, self.channel_map)

    @property
    def parameters(self):
        return {
            'access_address': self.access_address,
            'crc_init': self.crc_init,
            'phy': self.phy,
        }

    def next_event(self):
        self.anchor += self.interval * LL_PERIODIC_INTERVAL_UNIT_US
        self.counter = (self.counter + 1) & LL_EVENT_COUNTER_MASK

    def next_free_event(self, tester, *, lead_us=1000):
        """Move to the next event the Lower Tester can still serve.

        For a train the test serves itself: its events that passed while the
        Upper Tester waited go unserved.
        """
        while self.anchor < tester.radio.now_us + lead_us:
            self.next_event()

    async def receive(self, tester, *, required=True, adi=False):
        """Receive one IUT event; with ``adi``, require the ADI field.

        ``chain`` requires every AUX_CHAIN_IND to repeat the AUX_SYNC_IND ADI
        (Core Vol 6, Part B, 2.3.1.8, Table 2.7 C.1).
        """
        packet = await tester.receive(
            self.channel,
            start_us=max(tester.radio.now_us + 1, self.anchor - 1),
            duration_us=max(1000, self.anchor - tester.radio.now_us + 3000),
            **self.parameters,
        )
        if packet is None:
            assert not required, f'periodic PDU absent: {self}'
            self.next_event()
            return None
        assert packet.valid_crc
        assert packet.phy == self.phy
        assert packet.pdu[0] & PDU_ADV_TYPE_MASK == AdvertisingPduType.ADV_EXT_IND
        assert self.anchor <= packet.start_us < self.anchor + self.offset_unit
        assert packet.pdu[PDU_HEADER_SIZE] >> PDU_ADV_EXT_HEADER_LENGTH_BITS == (
            AdvertisingMode.NONCONNECTABLE_NONSCANNABLE
        )
        fields = decode_extended(packet.pdu)
        assert (
            'address' not in fields and 'target' not in fields and 'sync' not in fields
        )
        assert ('adi' in fields) == adi, 'unexpected AUX_SYNC_IND ADI presence'
        self.received_adi = (
            int.from_bytes(fields['adi'], 'little') if 'adi' in fields else None
        )
        payload = await chain(
            tester, packet, fields, expected_phy=self.phy, **self.parameters
        )
        self.anchor = packet.start_us
        self.next_event()
        return payload

    async def transmit(self, tester, data=b'periodic', *, adi=None):
        if self.pawr is not None:
            for subevent in range(self.pawr[0]):
                await tester.transmit(
                    csa2_channel(
                        self.counter ^ subevent, self.access_address, self.channel_map
                    ),
                    ext_pdu(data=data, **({'adi': adi} if adi is not None else {})),
                    start_us=self.anchor + subevent * self.pawr[1] * 1250,
                    **self.parameters,
                )
            self.next_event()
            return
        for offset, wire in self.packets(data, adi=adi):
            await tester.transmit(
                self.channel,
                wire,
                start_us=self.anchor + offset,
                **self.parameters,
            )
        self.next_event()

    def packets(self, data, *, adi=None):
        """Pack independent AUX_SYNC/CHAIN PDUs with full nonfinal payloads.

        With ``adi`` (SID << 12 | DID), every PDU carries that ADI field (Core
        Vol 6, Part B, 2.3.1.7 and 2.3.1.8, Table 2.7 C.1).
        """
        offset = consumed = 0
        common = {'adi': adi} if adi is not None else {}
        while True:
            more = len(data) - consumed > (
                PDU_ADV_EXT_PAYLOAD_SIZE_MAX - len(ext_pdu(**common)) + PDU_HEADER_SIZE
            )
            pointer = aux_pointer(self.channel, PDU_ADV_OFFSET_UNIT_30_US, self.phy)
            fields = common | ({'aux': pointer} if more else {})
            capacity = (
                PDU_ADV_EXT_PAYLOAD_SIZE_MAX - len(ext_pdu(**fields)) + PDU_HEADER_SIZE
            )
            chunk = data[consumed : consumed + capacity]
            if more:
                duration = airtime_us(self.phy, len(ext_pdu(**fields, data=chunk)))
                distance = (
                    (duration + LL_MAFS_US + PDU_ADV_OFFSET_UNIT_30_US - 1)
                    // PDU_ADV_OFFSET_UNIT_30_US
                    * PDU_ADV_OFFSET_UNIT_30_US
                )
                fields['aux'] = aux_pointer(self.channel, distance, self.phy)
            yield offset, ext_pdu(**fields, data=chunk)
            consumed += len(chunk)
            if not more:
                break
            offset += distance

    def sync_info(self, reference_us):
        """The SyncInfo of an advertising PDU that starts at ``reference_us``:
        it describes the next event, or has syncPacketWindowOffset 0 when that
        event is too far to represent."""
        return encode_sync_info(
            self.anchor - reference_us,
            in_advertising_pdu=True,
            interval=self.interval,
            channel_map=self.channel_map,
            access_address=self.access_address,
            crc_init=self.crc_init,
            counter=self.counter,
        )

    def announcing(self, tester, **options):
        """Announce the train each advertising event while the Upper Tester
        waits; an ``Advertiser`` that takes ``announce()``'s options."""

        def advertise(channel, start_us):
            return self.announce(
                tester, start=start_us, primary_channel=channel, **options
            )

        return Advertiser(
            tester, advertise, duration_us=self.announcement_us(**options)
        )

    def announcement_us(
        self, *, auxiliary_offset=600, acad=b'', data=b'announcement', **_
    ):
        """The radio time one ``announce()`` takes, before the next can start."""
        if self.pawr is not None:
            acad += bytes(PAWR_ACAD_SIZE)
        announcement = ext_pdu(
            address=PEER_ADDRESS,
            adi=0,
            sync=bytes(PDU_ADV_SYNC_INFO_SIZE),
            data=data,
            acad=acad,
        )
        return ROLE_LEAD_US + auxiliary_offset + airtime_us(self.phy, len(announcement))

    async def announce(
        self,
        tester,
        *,
        sid=3,
        start=None,
        primary_phy=Phy.LE_1M,
        primary_channel=37,
        address=PEER_ADDRESS,
        auxiliary_offset=600,
        acad=b'',
        data=b'announcement',
    ):
        start = tester.radio.now_us + 100 if start is None else start
        if self.pawr is not None:
            acad += bytes([PAWR_ACAD_SIZE - 1, 0x32]) + struct.pack(
                '<IBBBB', self.rsp_aa, *self.pawr
            )
        auxiliary = start + auxiliary_offset
        while self.anchor < auxiliary + PDU_ADV_OFFSET_UNIT_30_US:
            # SyncInfo describes an upcoming event, also of a silent train.
            self.next_event()
        sync = self.sync_info(auxiliary)
        pointer = aux_pointer(0, auxiliary - start, self.phy)
        await tester.transmit(
            primary_channel,
            ext_pdu(adi=sid << 12, aux=pointer),
            start_us=start,
            phy=primary_phy,
        )
        await tester.transmit(
            0,
            ext_pdu(
                address=address,
                adi=sid << 12,
                sync=sync,
                data=data,
                acad=acad,
            ),
            start_us=auxiliary,
            phy=self.phy,
        )


async def terminate_sync(tester, handle, *, serving=()):
    """Terminate sync ``handle``, serving the roles ``serving`` names. Its
    reports from before the reply belong to the ended sync: the IUT reported
    the events it received until it took the command."""
    await tester.ut.command(
        hci.HCI_LE_Periodic_Advertising_Terminate_Sync_Command(handle),
        serving=serving,
    )
    tester.ut.take_before(
        tester.ut.last_command_event,
        lambda event: isinstance(event, PERIODIC_REPORTS)
        and event.sync_handle == handle,
    )


@dataclass
class PeriodicAdvertiser(Role):
    """Interleave one independent periodic train with its extended announcements.

    The Lower Tester keeps the train up from its first ``transmit()`` until
    ``release()``.
    """

    train: PeriodicTrain
    next_advertisement: int
    advertising_interval_us: int
    sid: int = 3
    address: hci.Address = LOWER_PERIPHERAL_PUBLIC_ADDRESS
    auxiliary_offset_us: int = 600
    advertising: bool = True
    primary_phy: Phy = Phy.LE_1M
    acad: bytes = b''
    # The tester and the train's latest data and ADI, once it transmits.
    tester: object = field(default=None, repr=False, compare=False)
    data: bytes = field(default=b'', repr=False, compare=False)
    adi: int | None = field(default=None, repr=False, compare=False)
    # Each event's data not yet matched to an IUT report, and whether the
    # Lower Tester kept it up while the Upper Tester waited.
    sent: deque = field(default_factory=deque, repr=False, compare=False)

    @property
    def keep_us(self):
        """When the next announcement or periodic event starts."""
        due = self.train.anchor
        if self.advertising:
            due = min(due, self.next_advertisement)
        return due - ROLE_LEAD_US

    async def keep(self):
        """Send the next announcement, or repeat the latest data in the next
        periodic event, as a conformance tester does."""
        tester = self.tester
        if self.advertising and self.next_announcement_end(tester) < self.train.anchor:
            await self.announce_next(tester)
        elif self.train.anchor < tester.radio.now_us + ROLE_LEAD_US:
            # The radio served another role at this event: let it pass, so
            # the tester serves the role due next.
            while self.train.anchor < tester.radio.now_us + ROLE_LEAD_US:
                self.train.next_event()
        else:
            await self.transmit(tester, self.data, adi=self.adi, kept=True)

    def release(self):
        """The Lower Tester stops this periodic train."""
        if self.tester is not None:
            super().release()

    async def announce_until(self, tester, target):
        """Send the announcements that end before ``target``."""
        while self.advertising and self.next_announcement_end(tester) < target:
            await self.announce_next(tester)

    def next_announcement_end(self, tester):
        announcement = ext_pdu(
            address=self.address,
            adi=self.sid << PDU_ADV_ADI_DID_BITS,
            sync=bytes(PDU_ADV_SYNC_INFO_SIZE),
            data=b'announcement',
            acad=self.acad,
        )
        budget = (
            self.auxiliary_offset_us
            + airtime_us(self.train.phy, len(announcement))
            + LL_MAFS_US
        )
        return self._announcement_start(tester) + budget

    def _announcement_start(self, tester):
        return max(self.next_advertisement, tester.radio.now_us + ANNOUNCEMENT_GUARD_US)

    async def announce_next(self, tester):
        start = self._announcement_start(tester)
        await self.train.announce(
            tester,
            start=start,
            sid=self.sid,
            address=self.address,
            auxiliary_offset=self.auxiliary_offset_us,
            primary_phy=self.primary_phy,
            acad=self.acad,
        )
        self.next_advertisement = start + self.advertising_interval_us

    async def transmit(self, tester, data, *, adi=None, kept=False):
        """Transmit the next periodic event; from then on, keep up the train."""
        self.tester, self.data, self.adi = tester, data, adi
        tester.keep(self)
        while self.train.anchor < tester.radio.now_us + ROLE_LEAD_US:
            # The radio served another Lower Tester role at this event.
            self.train.next_event()
        await self.announce_until(tester, self.train.anchor)
        await self.train.transmit(tester, data, adi=adi)
        self.sent.append((data, kept))

    async def reports(self, tester, data, *, handle=None, serving=()):
        """Return the IUT's report fragments of the next event sent with ``data``.

        Before them, the IUT may report the events the Lower Tester kept up
        while the Upper Tester waited. Each report must match, in order, an
        event the Lower Tester sent. ``handle`` selects this train's reports
        among those of other trains, which ``serving`` names to serve too.
        """

        def mine(event):
            return isinstance(event, PERIODIC_REPORTS) and (
                handle is None or event.sync_handle == handle
            )

        while True:
            fragments = [await tester.ut.event(mine, serving=(self, *serving))]
            while fragments[-1].data_status == DATA_INCOMPLETE_MORE_TO_COME:
                fragments.append(await tester.ut.event(mine, serving=(self, *serving)))
            joined = b''.join(fragment.data for fragment in fragments)
            complete = fragments[-1].data_status == DATA_COMPLETE
            while True:
                assert self.sent, ('report of no event the Lower Tester sent', joined)
                sent, kept = self.sent.popleft()
                if sent == joined or not complete and sent.startswith(joined):
                    break
            if not kept and sent == data:
                return fragments


async def scan_periodic_advertiser(tester):
    await tester.ut.command(scan_parameters(extended=True))
    await tester.ut.command(hci.HCI_LE_Set_Extended_Scan_Enable_Command(1, 0, 0, 0))
    train = PeriodicTrain(tester.radio.now_us + 100_000)
    with train.announcing(tester) as announcer:
        event = await tester.ut.event(
            hci.HCI_LE_Extended_Advertising_Report_Event, serving=(announcer,)
        )
    (report,) = event.reports
    assert report.address == PEER_ADDRESS and report.advertising_sid == 3
    assert report.periodic_advertising_interval == train.interval
    assert (report.event_type >> hci.HCI_LE_EXT_ADV_REPORT_DATA_STATUS_SHIFT) == 0
    return train
