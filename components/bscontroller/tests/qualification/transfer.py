# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Independent Lower Tester for Periodic Advertising Sync Transfer.

The Lower Tester serves one ACL connection and one periodic train on its single
radio, in time order. LL_PERIODIC_SYNC_IND (Core Vol 6, Part B, 2.4.2.27) is
encoded and decoded here, and its SyncInfo (2.3.4.6) in packets.py, without
Controller codecs.
"""

import math
import struct
from dataclasses import dataclass

from bscontroller import hci
from bscontroller.hci import HCI_LE_PERIODIC_SYNC_TIMEOUT_MIN
from bscontroller.linklayer import (
    LL_CONN_INTERVAL_UNIT_US,
    LL_EVENT_COUNTER_MASK,
    LL_PERIODIC_INTERVAL_UNIT_US,
    PDU_DATA_LLID_MASK,
    PDU_HEADER_SIZE,
    ControlOpcode,
    LlId,
)
from bscontroller.radio.base import Phy
from tests.qualification.air_tester import ROLE_LEAD_US, Role
from tests.qualification.hci_rules import ends_connection
from tests.qualification.packets import (
    LOWER_CENTRAL_PUBLIC_ADDRESS,
    LOWER_PERIPHERAL_PUBLIC_ADDRESS,
    SyncInfo,
    airtime_us,
    encode_sync_info,
)
from tests.qualification.peer import (
    PEER_FEATURES,
    change_phy,
    establish,
    exchange_features,
    phy_bit,
)
from tests.qualification.periodic import PeriodicTrain, terminate_sync
from tests.support import LE_EVENT_MASK_V1

Opcode = ControlOpcode
ErrorCode = hci.HCI_ErrorCode
RECEIVED = hci.HCI_LE_Periodic_Advertising_Sync_Transfer_Received_Event
RECEIVED_V2 = hci.HCI_LE_Periodic_Advertising_Sync_Transfer_Received_V2_Event
REPORT = hci.HCI_LE_Periodic_Advertising_Report_Event
TransferParameters = (
    hci.HCI_LE_Set_Periodic_Advertising_Sync_Transfer_Parameters_Command
)

# The Lower Tester advertiser, distinct from its ACL addresses.
ADVERTISER = hci.Address('00:5A:A5:00:5A:A5', hci.AddressType.PUBLIC_DEVICE)

# Selected bound on connection events before an expected event or PDU.
RESPONSE_EVENTS = 64


# Figure 2.48: ID, SyncInfo, connEventCount, lastPaEventCounter, SID/AType/SCA,
# PHY, AdvA, syncConnEventCount. The opcode precedes these 34 octets.
CTRDATA = struct.Struct('<H18sHHBB6sH')
PERIODIC_SYNC_SIZE = 1 + CTRDATA.size
# 2.4.2.27: a lastPaEventCounter more than one event away must be within 5 s.
COUNTER_SPAN_US = 5_000_000
# A data channel Access Address distinct from the Lower Tester ACL.
TRAIN_ACCESS_ADDRESS = 0x9DDE2508
TRAIN_CRC_INIT = 0x445566
# The advertiser SCA carried in the Lower Tester's SyncInfo: 50 ppm.
TRAIN_SCA = 5
SERVICE_DATA = 0x5AA5
# Free radio time kept before each connection anchor, and after now.
GUARD_US = 1500
PREPARATION_US = 100


def signed(value):
    """The nearest signed distance of a 16-bit counter difference."""
    value &= LL_EVENT_COUNTER_MASK
    return value - (LL_EVENT_COUNTER_MASK + 1) if value & 0x8000 else value


@dataclass(frozen=True)
class SyncIndication:
    identifier: int
    sync_info: bytes
    event: int
    last: int
    sid: int
    random: bool
    sca: int
    phy: int
    address: bytes
    sync_event: int
    pawr: tuple[int, int, int, int] | None = None
    rsp_aa: int = 0

    def encode(self):
        return (
            bytes(
                [
                    Opcode.LL_PERIODIC_SYNC_WR_IND
                    if self.pawr
                    else Opcode.LL_PERIODIC_SYNC_IND
                ]
            )
            + CTRDATA.pack(
                self.identifier,
                self.sync_info,
                self.event,
                self.last,
                self.sid | int(self.random) << 4 | self.sca << 5,
                self.phy,
                self.address,
                self.sync_event,
            )
            + (struct.pack('<IBBBB', self.rsp_aa, *self.pawr) if self.pawr else b'')
        )

    @classmethod
    def decode(cls, payload):
        responses = payload[0] == Opcode.LL_PERIODIC_SYNC_WR_IND
        assert payload[0] in (
            Opcode.LL_PERIODIC_SYNC_IND,
            Opcode.LL_PERIODIC_SYNC_WR_IND,
        )
        assert len(payload) == PERIODIC_SYNC_SIZE + (8 if responses else 0)
        identifier, info, event, last, flags, phy, address, sync_event = CTRDATA.unpack(
            payload[1:PERIODIC_SYNC_SIZE]
        )
        return cls(
            identifier,
            info,
            event,
            last,
            flags & 0x0F,
            bool(flags & 0x10),
            flags >> 5,
            phy,
            address,
            sync_event,
            tuple(payload[-4:]) if responses else None,
            int.from_bytes(payload[-8:-4], 'little') if responses else 0,
        )


def train_anchor(train, counter):
    """Anchor of any event of ``train``, on its own interval grid."""
    return (
        train.anchor
        + signed(counter - train.counter)
        * train.interval
        * LL_PERIODIC_INTERVAL_UNIT_US
    )


def lower_train(link, *, interval=96, phy=Phy.LE_1M, pawr=False):
    """A Lower Tester train phased between connection events.

    The anchor sits half the shorter of the two intervals after a connection
    anchor. With one interval a multiple of the other, the train and the
    connection never contend for the single Lower Tester radio.
    """
    connection_us = link.parameters.interval * LL_CONN_INTERVAL_UNIT_US
    interval_us = interval * LL_PERIODIC_INTERVAL_UNIT_US
    assert interval_us % connection_us == 0 or connection_us % interval_us == 0
    return PeriodicTrain(
        link.anchor + 2 * connection_us + min(connection_us, interval_us) // 2,
        interval,
        0x1234,
        TRAIN_ACCESS_ADDRESS,
        TRAIN_CRC_INIT,
        phy=phy,
        pawr=(2, 6, 1, 10) if pawr else None,
    )


def event_data(counter):
    """Periodic data naming its paEventCounter (LL.TS 4.3.7.5 Step 2)."""
    return b'event' + counter.to_bytes(2, 'little')


class TransferSession(Role):
    """Serve one connection and one train on the Lower Tester's single radio.

    ``mode`` is 'transmit' (Lower Tester train), 'receive' (IUT train),
    'silent' (the train's events pass without a packet) or 'off'. Optional
    ``announce`` sends ADV_EXT_IND/AUX_ADV_IND SyncInfo once per interval.
    A session without a train serves the connection alone.
    """

    def __init__(self, tester, link, train=None, *, mode='transmit', adi=None):
        self.tester, self.link, self.train = tester, link, train
        self.mode = mode
        self.adi = adi
        self.data = event_data
        self.announce = None
        self.announcements = 0
        self.sent = []
        self.received = []
        # The connection is a role of its own; the session keeps up the train.
        tester.keep(self)

    @property
    def interval_us(self):
        return self.link.parameters.interval * LL_CONN_INTERVAL_UNIT_US

    @property
    def handle(self):
        """The connection's handle: the session ends with the connection."""
        return self.link.handle

    @property
    def now_us(self):
        return self.tester.radio.now_us

    @property
    def ended(self):
        """The session ends with the connection."""
        return self.link.ended

    def iut_event(self, event):
        """End with the IUT's side of the connection."""
        if ends_connection(event, self.link.handle):
            self.release()

    @property
    def keep_us(self):
        """When the train's next event starts, if the Lower Tester serves it."""
        if self.train is None or self.mode not in ('transmit', 'receive'):
            return math.inf
        return self.train.anchor - ROLE_LEAD_US

    async def keep(self):
        """Serve the train's next event while the test waits for the IUT."""
        if self.train.anchor <= self.now_us + PREPARATION_US:
            # The radio served another role at this event: let it pass, so
            # the tester serves the role due next.
            while self.train.anchor <= self.now_us + PREPARATION_US:
                self.train.next_event()
            return
        await self._train_event()

    def catch_up(self):
        """Skip connection events whose anchor already passed (Core 4.5.1)."""
        self.link.skip_until(self.now_us + GUARD_US)

    def _budget(self):
        """Radio time for one train event before the next connection event.

        The IUT schedules its own train clear of its connection events, so an
        IUT train event that runs late only costs the Lower Tester that
        connection event (see catch_up).
        """
        airtime = airtime_us(self.train.phy, PDU_HEADER_SIZE + 64)
        if self.train.pawr is not None and self.mode == 'transmit':
            airtime += (self.train.pawr[0] - 1) * self.train.pawr[1] * 1250
        return airtime + 300

    async def _fill(self):
        # The Lower Tester's own train keeps clear of the connection. An IUT
        # train event may end just before the IUT's next connection event:
        # the Lower Tester takes it if it starts in time (see _budget).
        limit = self.link.anchor - (
            GUARD_US if self.mode == 'transmit' else PREPARATION_US
        )
        if self.announce is not None and self.train is not None:
            # After the previous connection event; the varying phase keeps a
            # long Coded preamble from always meeting the same IUT receive-window
            # boundary.
            self.announcements += 1
            start = (
                self.link.anchor
                - self.interval_us
                + self.interval_us // 10
                + self.announcements * 337 % 1000
            )
            if start > self.now_us + PREPARATION_US:
                await self.train.announce(self.tester, start=start, **self.announce)
        while self.train is not None and self.mode != 'off':
            anchor = self.train.anchor
            if anchor + self._budget() >= limit:
                break
            if anchor <= self.now_us + PREPARATION_US or self.mode == 'silent':
                self.train.next_event()
                continue
            await self._train_event()

    async def _train_event(self):
        counter = self.train.counter
        if self.mode == 'transmit':
            adi = self.adi(counter) if self.adi is not None else None
            await self.train.transmit(self.tester, self.data(counter), adi=adi)
            self.sent.append(counter)
        else:
            payload = await self.train.receive(self.tester, required=False)
            if payload is not None:
                self.received.append((counter, payload))

    async def step(self, payload=b'', *, llid=LlId.CONTINUATION):
        """Serve train events before the next connection event, then that event."""
        self.catch_up()
        await self._fill()
        self.catch_up()
        return await self.link.exchange(
            payload, llid=llid if payload else LlId.CONTINUATION
        )

    async def run(self, events):
        for _ in range(events):
            await self.step()

    async def run_for(self, duration_us):
        end = self.now_us + duration_us
        while self.link.anchor < end:
            await self.step()

    async def send_control(self, payload):
        """Send a control PDU and require its acknowledgement.

        A Lower Tester Peripheral transmits after accepting the IUT packet, so
        its SN is known only after the exchange; the IUT acknowledges in its
        next packet. A Lower Tester Central receives the acknowledgement in the
        same exchange.
        """
        sent = self.link.sn
        await self.step(payload, llid=LlId.CONTROL)
        if self.link.central:
            sent = self.link.sn
            await self.step()
        assert self.link.sn != sent, 'LL Control PDU not acknowledged'

    async def terminate(self):
        """The Lower Tester terminates the connection; the IUT acknowledges
        and reports it.

        The termination is served on the connection grid, so a long connection
        interval cannot delay the acknowledgement past the HCI observation.
        """
        reason = ErrorCode.REMOTE_USER_TERMINATED_CONNECTION_ERROR
        await self.send_control(bytes([Opcode.LL_TERMINATE_IND, reason]))
        event = await self.tester.ut.event(hci.HCI_Disconnection_Complete_Event)
        assert (event.connection_handle, event.reason) == (self.link.handle, reason)

    async def expect_control(self, opcode):
        """Return an IUT control PDU, with the counter and anchor of the
        connection event in which the IUT first sent it."""
        for _ in range(32):
            packet = await self.step()
            if (
                packet is not None
                and packet.pdu[0] & PDU_DATA_LLID_MASK == LlId.CONTROL
                and len(packet.pdu) > PDU_HEADER_SIZE
                and packet.pdu[PDU_HEADER_SIZE] == opcode
            ):
                counter, anchor = self.link.first_sent
                return packet.pdu[PDU_HEADER_SIZE:], counter, anchor
        raise AssertionError(f'LL control {Opcode(opcode).name} not received')

    async def until(self, predicate, *, events):
        """Serve connection events until an HCI event matches; None otherwise."""
        for _ in range(events):
            if (event := self.tester.ut.take(predicate)) is not None:
                return event
            await self.step()
        return self.tester.ut.take(predicate)

    async def command(self, command, status=ErrorCode.SUCCESS):
        """An HCI command, serving the connection and the train meanwhile."""
        result = await self.tester.ut.command(
            command, status, serving=(self.link, self)
        )
        self.catch_up()
        return result

    async def terminate_sync(self, handle):
        """Terminate sync ``handle``, serving the connection and the train."""
        await terminate_sync(self.tester, handle, serving=(self.link, self))
        self.catch_up()

    def take_all(self, kind):
        found = []
        while (
            event := self.tester.ut.take(lambda item: isinstance(item, kind))
        ) is not None:
            found.append(event)
        return found

    def reports(self, handle=None):
        reports = self.take_all(
            (REPORT, hci.HCI_LE_Periodic_Advertising_Report_V2_Event)
        )
        reports = [report for report in reports if report.data_status != 0xFF]
        assert handle is None or all(report.sync_handle == handle for report in reports)
        return reports

    def transfers(self):
        events = self.take_all((RECEIVED, RECEIVED_V2))
        assert all(type(event) is self.received_type for event in events)
        return events

    @property
    def received_type(self):
        return (
            RECEIVED_V2
            if self.train is not None and self.train.pawr is not None
            else RECEIVED
        )

    def indication(
        self,
        *,
        event_offset=0,
        counter=None,
        last=None,
        sid=5,
        address,
        phy=None,
        identifier=SERVICE_DATA,
        sca=0,
    ):
        """The Lower Tester's PDU for its train, sent in the next connection event.

        connEventCount is that event plus ``event_offset``; SyncInfo points at
        ``counter``, by default the train's next event. lastPaEventCounter
        defaults to the event before it. SCA 0 matches the source's RFU 000.
        """
        self.catch_up()
        train = self.train
        reference = self.link.anchor + event_offset * self.interval_us
        if counter is None:
            # A train the session does not serve still runs on its schedule.
            while train.anchor < reference:
                train.next_event()
        counter = train.counter if counter is None else counter & LL_EVENT_COUNTER_MASK
        sync_info = encode_sync_info(
            train_anchor(train, counter) - reference,
            in_advertising_pdu=False,
            interval=train.interval,
            channel_map=train.channel_map,
            access_address=train.access_address,
            crc_init=train.crc_init,
            counter=counter,
            sca=TRAIN_SCA,
        )
        return SyncIndication(
            identifier,
            sync_info,
            (self.link.counter + event_offset) & LL_EVENT_COUNTER_MASK,
            ((counter - 1) if last is None else last) & LL_EVENT_COUNTER_MASK,
            sid,
            address.is_random,
            sca,
            phy_bit(train.phy) if phy is None else phy,
            bytes(address),
            (self.link.counter - 1) & LL_EVENT_COUNTER_MASK,
            train.pawr,
            train.rsp_aa if train.pawr is not None else 0,
        ).encode()


def transferred_anchor(indication, counter, anchor, interval_us):
    """Tnominal of the described event on the receiving connection grid."""
    info = SyncInfo.decode(indication.sync_info)
    return (
        anchor + signed(indication.event - counter) * interval_us + info.delay_us,
        info,
    )


def check_received(event, link, train, *, sid, address, address_type=None, status=0):
    """Transfer Received [v1] fields (Vol 4, Part E, 7.7.65.24)."""
    assert type(event) is (RECEIVED_V2 if train.pawr else RECEIVED)
    if train.pawr:
        assert (
            event.num_subevents,
            event.subevent_interval,
            event.response_slot_delay,
            event.response_slot_spacing,
        ) == train.pawr
    assert event.status == status
    assert event.connection_handle == link.handle
    assert event.service_data == SERVICE_DATA
    assert event.advertising_sid == sid
    assert event.advertiser_address == address
    assert event.advertiser_address_type == (
        address.address_type if address_type is None else address_type
    )
    assert event.advertiser_phy == train.phy
    assert event.periodic_advertising_interval == train.interval
    assert event.advertiser_clock_accuracy == TRAIN_SCA
    if status == ErrorCode.SUCCESS:
        assert 0 <= event.sync_handle <= 0x0EFF


def sync_timeout(interval, factor):
    """Sync_Timeout of ``factor`` periodic intervals, in 10-ms units.

    A selected floor applies the HCI minimum of 100 ms to short trains
    (Core Vol 4, Part E, 7.8.91).
    """
    return max(
        HCI_LE_PERIODIC_SYNC_TIMEOUT_MIN,
        -(-factor * interval * LL_PERIODIC_INTERVAL_UNIT_US // 10_000),
    )


async def transfer_link(
    tester, *, central, phy=Phy.LE_1M, interval=24, timeout=100, pawr=False
):
    """Initial Condition: connected on the selected PHY, LE 1M establishment.

    Extended commands establish the link: after a legacy advertising command,
    the transfer-mode commands are Command Disallowed (Core Vol 4, Part E,
    3.1.1).
    """
    link = await establish(
        tester,
        central=central,
        extended=True,
        interval=interval,
        timeout=timeout,
        peer_address=(
            LOWER_PERIPHERAL_PUBLIC_ADDRESS if central else LOWER_CENTRAL_PUBLIC_ADDRESS
        ),
    )
    if phy != Phy.LE_1M:
        await exchange_features(link, PEER_FEATURES)
        # A Central IUT answers LL_PHY_REQ with LL_PHY_UPDATE_IND, not a response
        # the remote form expects; its Host starts the procedure instead.
        await change_phy(tester, link, phy, local=central)
    if pawr:
        mask = LE_EVENT_MASK_V1 | sum(1 << (code - 1) for code in (0x24, 0x25, 0x26))
        await tester.ut.masks(le=mask, serving=(link,))
    return link


async def set_transfer_mode(session, mode, *, skip=0, timeout=None):
    train = session.train
    await session.command(
        TransferParameters(
            session.link.handle,
            mode,
            skip,
            sync_timeout(train.interval, 3) if timeout is None else timeout,
            0,
        )
    )


async def receive_transfer(session, *, sid, address=ADVERTISER, **expected):
    event = await session.until(
        lambda item: isinstance(item, session.received_type), events=RESPONSE_EVENTS
    )
    assert event is not None, 'no Periodic Advertising Sync Transfer Received'
    check_received(
        event, session.link, session.train, sid=sid, address=address, **expected
    )
    if session.train.pawr and event.status == 0 and session.train.pawr[0] > 1:
        await session.command(
            hci.HCI_LE_Set_Periodic_Sync_Subevent_Command(event.sync_handle, 0, [1])
        )
    return event
