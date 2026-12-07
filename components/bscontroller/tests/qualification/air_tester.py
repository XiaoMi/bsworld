# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Lower Tester on its PHY device: RF I/O, the timed roles it serves
while the test waits, and helpers that follow extended advertising chains."""

import asyncio
import csv
import math

from bs2g4phy import BSIM_IO_TIMEOUT_SECONDS

from bscontroller import hci
from bscontroller.hci import (
    HCI_LE_ADV_INTERVAL_MIN,
)
from bscontroller.linklayer import (
    LL_ADV_PRIMARY_CHANNELS,
    LL_MAFS_US,
    PDU_ADV_ACCESS_ADDRESS,
    PDU_ADV_ADI_SIZE,
    PDU_ADV_AUX_OFFSET_UNITS_MASK,
    PDU_ADV_CRC_INIT,
    PDU_ADV_EXT_HEADER_LENGTH_BITS,
    PDU_ADV_OFFSET_BITS,
    PDU_ADV_OFFSET_UNIT_30_US,
    PDU_ADV_OFFSET_UNIT_300_US,
    PDU_ADV_TYPE_MASK,
    PDU_HEADER_SIZE,
    AdvertisingMode,
    AdvertisingPduType,
)
from bscontroller.radio.base import (
    PHY_CODED_S8_FACTOR,
    PHY_OCTET_BITS,
    Phy,
)
from tests.qualification.hci_rules import HCI_REPLY_TIMEOUT_US
from tests.qualification.hci_tester import RemoteUpperTester, check_wait_budget
from tests.qualification.packets import (
    adv_pdu,
    airtime_us,
    crc24,
    decode_aux,
    decode_extended,
)

# How long before its event starts the Lower Tester starts to serve a role.
ROLE_LEAD_US = 150

# LL.TS.p28 timing verdicts permit a 2-us deviation from T_IFS.
IFS_TOLERANCE_US = 2


# The Lower Tester advertises every 20 ms.
ADVERTISING_EVENT_US = HCI_LE_ADV_INTERVAL_MIN * hci.HCI_LE_ADV_INTERVAL_UNIT_US


# While it waits for the IUT, the tester also checks for the IUT's HCI this
# long before a role's next event, so a test that goes on can still serve
# that event. It exceeds the free time any helper keeps before an event
# (transfer.GUARD_US).
HANDOVER_US = 2000


def _result_us(value) -> float:
    """The IUT time a ``serve()`` result bears, such as an HCI event's or the
    end of an Upper Tester run; infinite for a result without one."""
    time_us = getattr(value, 'time_us', None)
    return math.inf if time_us is None else time_us


async def transmit_frame(
    radio,
    channel,
    pdu,
    *,
    start_us,
    bad_crc=False,
    access_address=PDU_ADV_ACCESS_ADDRESS,
    crc_init=PDU_ADV_CRC_INIT,
    phy=Phy.LE_1M,
    coding=PHY_CODED_S8_FACTOR,
    power_dbm=0,
):
    """Send ``pdu`` on a Lower Tester ``radio`` with the Lower Tester's CRC
    (``packets.crc24``); return the frame's exclusive end time.

    With ``bad_crc``, the CRC has all 24 bits inverted, the LL.TS common
    invalid-CRC data.
    """
    crc = crc24(pdu, crc_init)
    if bad_crc:
        crc = bytes(octet ^ 0xFF for octet in crc)
    return await radio.transmit_frame(
        channel,
        pdu + crc,
        start_us=start_us,
        access_address=access_address,
        phy=phy,
        coding=coding,
        power_dbm=power_dbm,
        crc_valid=not bad_crc,
    )


async def receive_frame(
    radio, channel, until_us, *, crc_init=PDU_ADV_CRC_INIT, **parameters
):
    """``radio.receive()`` on a Lower Tester ``radio``. A frame the radio
    takes as CRC-valid must also carry the Lower Tester's CRC
    (``packets.crc24``) over its received octets."""
    frames = []
    previous = radio.on_air_packet

    def capture(frame):
        frames.append(frame)
        if previous is not None:
            previous(frame)

    radio.on_air_packet = capture
    try:
        packet = await radio.receive(channel, until_us, crc_init=crc_init, **parameters)
    finally:
        radio.on_air_packet = previous
    if packet is not None and packet.valid_crc:
        assert frames, 'a received frame without its octets'
        frame = frames[-1].packet
        assert frame == packet.pdu + crc24(packet.pdu, crc_init), (
            'CRC fails the Lower Tester check',
            frame.hex(),
        )
    return packet


class AirTester:
    """The Lower Tester, on its own PHY device, and the Upper Tester, ``ut``
    (a ``RemoteUpperTester``), which waits through ``serve()``.

    ``serve(*roles, until=...)`` serves the named roles (``Role``) event by
    event while the test waits. ``keep(role)`` marks a role up until
    ``release(role)``: a ``serve()`` that does not name it fails. Each role
    kept up hears each packet the tester receives and each HCI event the IUT
    reports.
    """

    def __init__(self, radio, output, *, results_dir, scan_max_coded_range_m=0):
        self.radio = radio
        self.output = output
        # Where the PHY writes its dumps, and the IXIT the tests read.
        self.results_dir = results_dir
        self.scan_max_coded_range_m = scan_max_coded_range_m
        self.roles = []
        # The peer Lower Testers on radios of their own, if any.
        self.peers = []
        self.ut = RemoteUpperTester(
            output,
            serve=self.serve,
            clock=lambda: self.radio.now_us,
            on_event=self.iut_event,
        )

    def iut_capture(self, kind):
        """The PHY's dump ``kind`` (``Tx``, ``Rx``, ``Txv2``...) of the IUT, the
        simulation's first device."""
        return self.results_dir / f'd_2G4_00.{kind}.csv'

    def keep(self, role):
        """Note that the Lower Tester has ``role`` up: each wait serves it."""
        if all(item is not role for item in self.roles):
            self.roles.append(role)

    def release(self, role):
        self.roles[:] = [item for item in self.roles if item is not role]

    def replace(self, role, successor):
        """Let ``successor`` keep up ``role``'s events in its place."""
        self.roles[:] = [successor if item is role else item for item in self.roles]

    def free_until_us(self, role):
        """When a role other than ``role`` next needs the radio."""
        return min(
            (other.keep_us for other in self.roles if other is not role),
            default=math.inf,
        )

    def reached(self, time_us):
        """A condition for ``serve()``: the tester's time reached ``time_us``."""
        return lambda: self.radio.now_us >= time_us

    def iut_event(self, event):
        """Pass an HCI event of the IUT to the roles kept up."""
        for role in list(self.roles):
            role.iut_event(event)

    def _kept(self):
        """The roles the tester still keeps up that have events to serve."""
        return [
            role for role in self.roles if self._live(role) and role.keep_us < math.inf
        ]

    def _live(self, role):
        """Whether ``role`` still needs the Lower Tester: it has not ``ended``,
        or, without ``ended``, the tester still keeps it up."""
        ended = getattr(role, 'ended', None)
        if ended is not None:
            return not ended
        return any(item is role for item in self.roles)

    async def serve(
        self, *roles, until, within_us=HCI_REPLY_TIMEOUT_US, name='condition'
    ):
        """Serve ``roles`` event by event until ``until()`` holds; return its
        value.

        The Lower Tester's step while the Upper Tester or the IUT works:
        ``until`` is a condition, such as on the HCI the IUT sent. The budget
        ``within_us`` starts now; None leaves the procedure to bound its own
        waits. Serving a role's event can carry the tester past the budget: a
        value that bears an IUT time, ``time_us``, then counts by it. A role
        that ``ended`` needs no more. A role the tester keeps up that
        ``roles`` does not name fails the wait. The tester checks ``until``
        after each role's event and at each of the IUT's sync points, where
        it sees what the IUT reported up to then, and serves a role's next
        event from HANDOVER_US before it: once ``until`` holds, the next test
        step can serve that event itself. ``name`` names the condition in the
        error of a wait that fails.
        """
        check_wait_budget(within_us)
        deadline = math.inf if within_us is None else self.radio.now_us + within_us
        unnamed = [
            role for role in self._kept() if all(role is not named for named in roles)
        ]
        assert not unnamed, ('the Lower Tester waits without serving', unnamed)
        while True:
            value = until()
            now = self.radio.now_us
            if value:
                if now <= deadline or _result_us(value) <= deadline:
                    return value
                break
            if now >= deadline:
                break
            role = min(
                (role for role in roles if self._live(role)),
                key=lambda role: role.keep_us,
                default=None,
            )
            if (
                role is not None
                and role.keep_us < deadline
                and role.keep_us - HANDOVER_US <= now
            ):
                await role.keep()
            else:
                target = min(self.ut.next_sync_us, deadline)
                if role is not None and role.keep_us < deadline:
                    target = min(target, role.keep_us - HANDOVER_US)
                await self.wait(target - now)
            # Take the HCI the IUT sent up to this time.
            await self.wait(0)
        raise AssertionError(f'{name} not met within {within_us} us')

    async def wait(self, duration_us):
        target = self.radio.now_us + duration_us
        # Equal-time WAIT is a real PHY barrier; Radio.advance_toward_us would skip it.
        self.radio.connection.wait_sync(target, BSIM_IO_TIMEOUT_SECONDS)
        self.radio.now_us = target
        # Dispatch HCI already queued by the completed device grant before advancing
        # again.
        await asyncio.sleep(0)

    async def receive(self, channel, *, duration_us=100_000, **parameters):
        packet = await asyncio.wait_for(
            receive_frame(
                self.radio, channel, self.radio.now_us + duration_us, **parameters
            ),
            BSIM_IO_TIMEOUT_SECONDS,
        )
        await self.wait(0)
        if packet is not None:
            self.output.write(
                f'RX {channel} {packet.start_us} {packet.end_us} {packet.pdu.hex()}\n'
            )
            self.output.flush()
            # A test step may serve a role's event with its own PDUs: the
            # role still hears the IUT, for its supervision.
            access_address = parameters.get('access_address', PDU_ADV_ACCESS_ADDRESS)
            for role in self.roles:
                role.heard(packet, access_address)
        return packet

    async def expect_pdu(self, channel=37, *, kind=None, **parameters):
        packet = await self.receive(channel, **parameters)
        assert packet is not None, f'no PDU on channel {channel}'
        assert (
            len(packet.pdu) >= PDU_HEADER_SIZE
            and packet.pdu[1] == len(packet.pdu) - PDU_HEADER_SIZE
        )
        assert packet.valid_crc
        if kind is not None:
            assert packet.pdu[0] & PDU_ADV_TYPE_MASK == kind
        return packet

    async def transmit(
        self,
        channel,
        pdu,
        *,
        start_us=None,
        bad_crc=False,
        access_address=PDU_ADV_ACCESS_ADDRESS,
        crc_init=PDU_ADV_CRC_INIT,
        phy=Phy.LE_1M,
        coding=PHY_CODED_S8_FACTOR,
        power_dbm=0,
    ):
        start_us = self.radio.now_us + 100 if start_us is None else start_us
        self.output.write(f'TX {channel} {start_us} {pdu.hex()} crc_bad={bad_crc}\n')
        self.output.flush()
        end = await asyncio.wait_for(
            transmit_frame(
                self.radio,
                channel,
                pdu,
                start_us=start_us,
                bad_crc=bad_crc,
                access_address=access_address,
                crc_init=crc_init,
                phy=phy,
                coding=coding,
                power_dbm=power_dbm,
            ),
            BSIM_IO_TIMEOUT_SECONDS,
        )
        await self.wait(0)
        return end


class Role:
    """A role of the Lower Tester, which ``AirTester.serve`` serves: a
    connection, a CIS, a periodic train or a BIG the Lower Tester transmits
    or observes, or advertising.

    A role has its ``tester``; ``keep_us``, when its next event starts; and
    ``keep()``, which serves that event without taking anything a later test
    step needs: if the event passed while the radio served another role,
    ``keep()`` lets it pass. ``heard(packet, access_address)`` gets each
    packet the tester receives, and ``iut_event(event)`` each HCI event the
    IUT reports; by default a role ignores them. A role that ends with the
    IUT's side of it, such as a connection, releases itself there, and has
    ``ended``. ``release()``, or the end of a ``with`` block, stops it.
    """

    tester: AirTester

    def release(self):
        """The Lower Tester stops serving the role."""
        self.tester.release(self)

    def heard(self, packet, access_address):
        """Note a packet the tester received, by any test step."""

    def iut_event(self, event):
        """Take an HCI event the IUT reported."""

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.release()


class Advertiser(Role):
    """The Lower Tester advertising, as a conformance tester does, while the test
    waits for the IUT.

    Each advertising event calls ``advertise(channel, start_us)`` for every
    primary channel in turn, one event every ``interval_us``: a scanning IUT
    listens on one channel at a time, from some time after the command that
    starts it. Each call takes up to ``duration_us`` of radio time; the
    advertiser leaves the rest of an event out rather than meet another
    role's event, as advertising timing is free and theirs is not.
    ``Advertiser.legacy`` sends one legacy PDU on each channel. ``release()``,
    or the end of a ``with`` block, ends advertising.
    """

    def __init__(
        self, tester, advertise, *, duration_us, interval_us=ADVERTISING_EVENT_US
    ):
        self.tester, self.advertise = tester, advertise
        self.duration_us, self.interval_us = duration_us, interval_us
        # When the next advertising event starts.
        self.next_us = tester.radio.now_us + ROLE_LEAD_US
        tester.keep(self)

    @classmethod
    def legacy(cls, tester, pdu, **options):
        def advertise(channel, start_us):
            return tester.transmit(channel, pdu, start_us=start_us)

        duration_us = ROLE_LEAD_US + airtime_us(Phy.LE_1M, len(pdu))
        return cls(tester, advertise, duration_us=duration_us, **options)

    @property
    def keep_us(self):
        return self.next_us - ROLE_LEAD_US

    async def keep(self):
        """Send the next advertising event, in the radio time other roles
        leave free."""
        tester = self.tester
        start = max(self.next_us, tester.radio.now_us + ROLE_LEAD_US)
        self.next_us = start + self.interval_us
        for channel in LL_ADV_PRIMARY_CHANNELS:
            if start + self.duration_us > tester.free_until_us(self):
                return
            await self.advertise(channel, start)
            start = tester.radio.now_us + ROLE_LEAD_US


class MultiAirTester(AirTester):
    """An ``AirTester`` with peer Lower Tester radios (``radio_peers``).

    The IUT stays in its own thread. While the main Lower Tester radio waits
    for its WAIT_END, the peer radios serve their PHY grants on the tester's
    loop.
    """

    async def wait(self, duration_us):
        target = self.radio.now_us + duration_us
        await asyncio.wait_for(
            self.radio.connection.wait(target), BSIM_IO_TIMEOUT_SECONDS
        )
        self.radio.now_us = target
        await asyncio.sleep(0)


async def check_scan_stopped(tester, reply):
    """Advertise during three scan intervals, covering all primary channels."""
    scan_window_us = 48 * hci.HCI_LE_SCAN_INTERVAL_UNIT_US
    deadline = tester.radio.now_us + len(LL_ADV_PRIMARY_CHANNELS) * scan_window_us
    with Advertiser.legacy(tester, adv_pdu()) as advertiser:
        await tester.serve(advertiser, until=tester.reached(deadline))
    assert not any(
        isinstance(event, hci.HCI_LE_Advertising_Report_Event)
        and event.arrival > reply.arrival
        for event in tester.ut.events
    ), 'advertising reported after scanning should have stopped'


def check_advertising_stopped(tester, connection_end, observation_end):
    """Check all primary channels without interrupting the connection peer."""
    with tester.iut_capture('Tx').open() as capture:
        for packet in csv.DictReader(capture):
            if (
                connection_end <= int(packet['start_time']) <= observation_end
                and int(packet['phy_address'], 16) == PDU_ADV_ACCESS_ADDRESS
            ):
                raw = bytes.fromhex(packet['packet'])
                assert raw[0] & PDU_ADV_TYPE_MASK != AdvertisingPduType.ADV_IND, (
                    'IUT continued advertising after accepting CONNECT_IND'
                )


async def follow_auxiliary(tester, packet, fields, **parameters):
    value = int.from_bytes(fields['aux'], 'little')
    phy = Phy((value >> (PHY_OCTET_BITS + PDU_ADV_OFFSET_BITS)) + 1)
    channel, offset = decode_aux(fields['aux'])
    unit = (
        PDU_ADV_OFFSET_UNIT_300_US
        if value & PDU_ADV_AUX_OFFSET_UNITS_MASK
        else PDU_ADV_OFFSET_UNIT_30_US
    )
    following = await tester.expect_pdu(
        channel,
        start_us=packet.start_us + offset - unit,
        duration_us=offset + 3000,
        **(parameters | {'phy': phy}),
    )
    assert (
        packet.start_us + offset <= following.start_us < packet.start_us + offset + unit
    )
    assert following.start_us - packet.end_us >= LL_MAFS_US
    return channel, following, decode_extended(following.pdu)


async def chain(
    tester,
    packet,
    fields,
    *,
    forbidden=('address', 'target', 'sync'),
    expected_phy=None,
    expected_coding=None,
    **parameters,
):
    """Reassemble a raw auxiliary chain and check ADI and every AuxPtr timing bound."""
    if expected_phy is not None:
        assert packet.phy == expected_phy
    if expected_coding is not None:
        assert packet.coding == expected_coding
    data = fields['data']
    adi = None if 'adi' in forbidden else fields.get('adi')
    while 'aux' in fields:
        _, packet, fields = await follow_auxiliary(tester, packet, fields, **parameters)
        if expected_phy is not None:
            assert packet.phy == expected_phy
        if expected_coding is not None:
            assert packet.coding == expected_coding
        assert packet.pdu[0] & PDU_ADV_TYPE_MASK == AdvertisingPduType.ADV_EXT_IND
        assert fields.get('adi') == adi
        assert (
            packet.pdu[PDU_HEADER_SIZE] >> PDU_ADV_EXT_HEADER_LENGTH_BITS
            == AdvertisingMode.NONCONNECTABLE_NONSCANNABLE
        )
        assert all(field not in fields for field in forbidden)
        data += fields['data']
    return data


async def receive_extended(tester, *, phy=Phy.LE_1M, primary_phy=Phy.LE_1M):
    primary = await tester.expect_pdu(
        kind=AdvertisingPduType.ADV_EXT_IND, duration_us=200_000, phy=primary_phy
    )
    fields = decode_extended(primary.pdu)
    channel, auxiliary, fields = await follow_auxiliary(tester, primary, fields)
    assert auxiliary.phy == phy
    assert (
        fields['adi'][:PDU_ADV_ADI_SIZE]
        == decode_extended(primary.pdu)['adi'][:PDU_ADV_ADI_SIZE]
    )
    return channel, auxiliary, fields
