# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Bluetooth LE radio endpoint for the BabbleSim 2.4 GHz PHY.

Maps Bluetooth radio operations to PHY transactions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
from threading import Event

from bs2g4phy import (
    BSIM_IO_TIMEOUT_SECONDS,
    NEVER,
    Modulation,
    PhyConnection,
    PhyEndpoint,
)
from bs2g4phy.ble import receive_coded, transmit_coded

from bscontroller.radio.base import (
    PHY_1M_BITRATE_BPS,
    PHY_1M_OCTET_TIME_US,
    PHY_2M_BITRATE_BPS,
    PHY_2M_OCTET_TIME_US,
    PHY_CODED_ADDRESS_TIME_US,
    PHY_CODED_FEC1_TIME_US,
    PHY_CODED_S8_FACTOR,
    RADIO_SWITCH_TIME_US,
    RADIO_TX_POWER_MAX_DBM,
    RADIO_TX_POWER_MIN_DBM,
    AirPacket,
    DueWorkLoop,
    Phy,
    RadioSwitch,
    Received,
    channel_frequency_mhz,
    wait_until_us,
)
from bscontroller.radio.packet import (
    PDU_ADV_ACCESS_ADDRESS,
    PDU_ADV_CRC_INIT,
    PDU_ADV_EXT_PAYLOAD_SIZE_MAX,
    PDU_CRC_SIZE,
    PDU_HEADER_SIZE,
    crc24,
)

# LL frame bounds include the PDU header and CRC.
LE_PACKET_SIZE_MIN = PDU_HEADER_SIZE + PDU_CRC_SIZE
LE_PACKET_SIZE_MAX = LE_PACKET_SIZE_MIN + PDU_ADV_EXT_PAYLOAD_SIZE_MAX


class BabbleSimRadio:
    """An LE radio on a BabbleSim PHY device.

    Attached to a Controller's loop (``attach_loop``), each TX, RX and wait
    first runs the loop's work due before it, and pauses at the loop's next
    timer for the work due then, such as the Host's input.
    """

    def __init__(
        self, *, switch_time_us: int = RADIO_SWITCH_TIME_US, blocking: bool = False
    ):
        self.connection: PhyConnection | None = None
        self.now_us = 0
        self.switch = RadioSwitch(switch_time_us=switch_time_us)
        self.on_air_packet: Callable[[AirPacket], None] | None = None
        self._blocking = blocking
        # Software timers run on the radio's own PHY time.
        self.clock = _ControllerClock(self)
        self._loop: DueWorkLoop | None = None

    def connect(self, endpoint: PhyEndpoint, *, stop: Event | None = None) -> None:
        """Connect to the PHY, blocking on wall time.

        Setting ``stop`` abandons the connection with ``InterruptedError``.
        """
        if self.connection is not None:
            raise RuntimeError('radio is already connected')
        connection = endpoint.connection(blocking=self._blocking)
        connection.connect(stop=stop)
        self.connection = connection

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def _connection(self) -> PhyConnection:
        if self.connection is None:
            raise RuntimeError('radio is not connected')
        return self.connection

    def attach_loop(self, loop: DueWorkLoop) -> None:
        """Run on ``loop``, a loop on ``clock``.

        The radio's PHY I/O then blocks the thread, so that no simulation time
        passes while the PHY works. Each TX, RX and wait first lets the work
        due before it run, and a TX or RX pauses at the loop's next deadline
        to run the work due then. Each also tells the loop when it returns to
        the Link Layer.
        """
        if not self._connection().blocking or loop.clock is not self.clock:
            raise ValueError(
                "the Controller loop requires the radio's own blocking clock"
            )
        self._loop = loop

    def synchronize(self, *, stop: Event | None = None) -> None:
        """Block for the PHY grant at the current time, without advancing it.

        Setting ``stop`` abandons the wait with ``InterruptedError``.
        """
        self._connection().wait_sync(self.now_us, BSIM_IO_TIMEOUT_SECONDS, stop=stop)

    async def settle(self) -> None:
        """Run the work due at the current time, such as Host input a timer
        delivers, and what it starts in turn."""
        if self._loop is None:
            await asyncio.sleep(0)
        else:
            await self._loop.run_due_now()

    async def _recheck_us(
        self,
        start_us: int,
        plan_us: int,
        wanted: Callable[[], bool] | None = None,
    ) -> int | None:
        """Run the work due before ``start_us``; return when to pause after it.

        Each timer's work runs at its own time, and ``wanted()`` is checked
        right after it: once false, this returns None there, so the Link Layer
        plans anew at once. The request returns to the Link Layer at
        ``plan_us``, unless the loop's next timer cuts it short.
        """
        if self._loop is None:
            return NEVER
        while True:
            deadline = await self._loop.run_due_now(plan_us)
            if wanted is not None and not wanted():
                return None
            if deadline is None or deadline >= start_us:
                return NEVER if deadline is None else deadline
            await self._connection().wait(deadline)
            self.now_us = deadline

    def _request(
        self,
        connection: PhyConnection,
        recheck_us: int,
        wanted: Callable[[], bool] | None = None,
        interrupt_at_us: Callable[[], int | None] | None = None,
    ):
        """A TX or RX that pauses at ``recheck_us`` for the loop's work.

        It ends at a pause once ``wanted()`` is false.
        """
        return connection.request(
            recheck_us=recheck_us,
            reevaluate=None
            if self._loop is None
            else partial(self._reevaluate, wanted, interrupt_at_us),
        )

    async def _reevaluate(
        self,
        wanted: Callable[[], bool] | None,
        interrupt_at_us: Callable[[], int | None] | None,
        now_us: int,
        abort_us: int,
    ) -> tuple[int, int]:
        assert self._loop is not None
        # The node's time is the pause's, for the work that runs at it.
        self.now_us = max(self.now_us, now_us)
        deadline = await self._loop.run_due_now()
        if wanted is not None and not wanted():
            # The work at the pause ended every use of the result; stop here.
            return now_us, NEVER
        if interrupt_at_us is not None and (limit := interrupt_at_us()) is not None:
            abort_us = min(abort_us, max(now_us, limit))
        return abort_us, NEVER if deadline is None else deadline

    @staticmethod
    def _modulation(phy: Phy) -> Modulation:
        return {
            Phy.LE_1M: Modulation.LE_1M,
            Phy.LE_2M: Modulation.LE_2M,
            Phy.LE_CODED: Modulation.LE_CODED,
        }[Phy(phy)]

    async def advance_toward_us(self, target_us: int) -> int:
        if not 0 <= target_us < NEVER:
            raise ValueError('target must be a finite uint64 time')
        if target_us > self.now_us:
            # The wait ends at the loop's next deadline, to run its work.
            target_us = min(target_us, await self._recheck_us(self.now_us, target_us))
            await self._connection().wait(target_us)
            self.now_us = target_us
        return self.now_us

    def earliest_start_us(self, channel: int, phy: Phy, *, transmit: bool) -> int:
        return self.switch.earliest_start_us(
            self.now_us, channel, phy, transmit=transmit
        )

    async def transmit(
        self,
        channel: int,
        pdu: bytes,
        *,
        start_us: int | None = None,
        access_address: int = PDU_ADV_ACCESS_ADDRESS,
        crc_init: int = PDU_ADV_CRC_INIT,
        phy: Phy = Phy.LE_1M,
        coding: int = PHY_CODED_S8_FACTOR,
        power_dbm: int = 0,
        wanted: Callable[[], bool] | None = None,
    ) -> int | None:
        return await self.transmit_frame(
            channel,
            pdu + crc24(pdu, crc_init),
            start_us=start_us,
            access_address=access_address,
            phy=phy,
            coding=coding,
            power_dbm=power_dbm,
            crc_valid=True,
            wanted=wanted,
        )

    async def transmit_frame(
        self,
        channel: int,
        packet: bytes,
        *,
        start_us: int | None,
        access_address: int,
        phy: Phy,
        coding: int,
        power_dbm: int,
        crc_valid: bool,
        wanted: Callable[[], bool] | None = None,
    ) -> int | None:
        """Transmit an LL PDU with its supplied CRC using the selected LE PHY.

        Returns the exclusive end time, or None once ``wanted()`` is false:
        then the frame is not sent, or ends at the pause that found it so.
        """
        phy = Phy(phy)
        duration_us = phy.airtime_us(len(packet) - PDU_CRC_SIZE, coding)
        if not RADIO_TX_POWER_MIN_DBM <= power_dbm <= RADIO_TX_POWER_MAX_DBM:
            raise ValueError('invalid LE transmit power')
        ready_us = self.earliest_start_us(channel, phy, transmit=True)
        start_us = ready_us if start_us is None else start_us
        if start_us < ready_us:
            raise ValueError('transmission starts before the radio is ready')
        connection = self._connection()
        # The transmission returns at its last tick.
        recheck_us = await self._recheck_us(
            start_us, start_us + duration_us - 1, wanted
        )
        if recheck_us is None:
            # The work due before the start ended every use of the frame.
            return None
        async with self._request(connection, recheck_us, wanted):
            try:
                if phy == Phy.LE_CODED:
                    await transmit_coded(
                        connection,
                        packet,
                        start_us=start_us,
                        fec1_end_us=start_us + PHY_CODED_FEC1_TIME_US,
                        end_us=start_us + duration_us,
                        address=access_address,
                        frequency_mhz=channel_frequency_mhz(channel),
                        coding=coding,
                        power_dbm=power_dbm,
                        on_time=self._set_time,
                    )
                else:
                    self.now_us = await connection.transmit_frame(
                        packet,
                        start_us=start_us,
                        end_us=start_us + duration_us,
                        address=access_address,
                        modulation=self._modulation(phy),
                        frequency_mhz=channel_frequency_mhz(channel),
                        power_dbm=power_dbm,
                    )
                if connection.abort_us < start_us + duration_us:
                    # Work at a pause ended every use of the frame: it stops
                    # there, and a partial frame is no air packet to capture.
                    return None
                if self.on_air_packet is not None:
                    self.on_air_packet(
                        AirPacket(
                            start_us,
                            channel,
                            access_address,
                            phy,
                            coding,
                            packet,
                            crc_valid=crc_valid,
                        )
                    )
                return self.now_us + 1
            finally:
                self.switch.complete(
                    channel, phy, transmit=True, end_us=self.now_us + 1
                )

    def _set_time(self, now_us: int) -> None:
        self.now_us = now_us

    async def receive(
        self,
        channel: int,
        until_us: int,
        *,
        start_us: int | None = None,
        deadline_us: int | None = None,
        access_address: int = PDU_ADV_ACCESS_ADDRESS,
        crc_init: int = PDU_ADV_CRC_INIT,
        accept_bad_crc: bool = False,
        phy: Phy = Phy.LE_1M,
        wanted: Callable[[], bool] | None = None,
        interrupt_at_us: Callable[[], int | None] | None = None,
    ) -> Received | None:
        phy = Phy(phy)
        abort = NEVER if deadline_us is None else deadline_us
        until_us = min(until_us, abort)
        start_us = self.now_us + 1 if start_us is None else start_us
        if start_us <= self.now_us:
            raise ValueError('reception must start after the current PHY time')
        start_us = max(start_us, self.earliest_start_us(channel, phy, transmit=False))
        if start_us >= until_us:
            # A preemptible search can return to the dispatcher at a timer
            # even when switching consumes all of its listening time.
            if interrupt_at_us is None:
                await wait_until_us(self, until_us)
            else:
                await self.advance_toward_us(until_us)
            return None
        connection = self._connection()

        def still_wanted() -> bool:
            # An interruption at or before the start leaves nothing to receive.
            limit = None if interrupt_at_us is None else interrupt_at_us()
            return (wanted is None or wanted()) and (limit is None or start_us < limit)

        # A frame can end the reception at any time after its start.
        recheck_us = await self._recheck_us(start_us, start_us, still_wanted)
        if recheck_us is None:
            return None
        if interrupt_at_us is not None and (limit := interrupt_at_us()) is not None:
            abort = min(abort, limit)
            until_us = min(until_us, abort)
        async with self._request(connection, recheck_us, wanted, interrupt_at_us):
            try:
                coding = 0
                if phy == Phy.LE_CODED:
                    coded = await receive_coded(
                        connection,
                        start_us=start_us,
                        until_us=until_us,
                        deadline_us=abort,
                        address=access_address,
                        frequency_mhz=channel_frequency_mhz(channel),
                        sync_us=PHY_CODED_ADDRESS_TIME_US,
                        header_us=PDU_HEADER_SIZE * PHY_1M_OCTET_TIME_US,
                        packet_size=(LE_PACKET_SIZE_MIN, LE_PACKET_SIZE_MAX),
                        on_time=self._set_time,
                    )
                    if coded is None:
                        return None
                    result, coding = coded
                else:
                    result = await connection.receive_frame(
                        start_us=start_us,
                        until_us=until_us,
                        deadline_us=abort,
                        address=access_address,
                        modulation=self._modulation(phy),
                        frequency_mhz=channel_frequency_mhz(channel),
                        sync_us=phy.address_us,
                        header_us=PDU_HEADER_SIZE
                        * (
                            PHY_2M_OCTET_TIME_US
                            if phy == Phy.LE_2M
                            else PHY_1M_OCTET_TIME_US
                        ),
                        bitrate=PHY_2M_BITRATE_BPS
                        if phy == Phy.LE_2M
                        else PHY_1M_BITRATE_BPS,
                        packet_size=(LE_PACKET_SIZE_MIN, LE_PACKET_SIZE_MAX),
                        on_address=self._set_time,
                    )
                self.now_us = result.last_us
                if (
                    result.last_us >= min(abort, connection.abort_us)
                    or not result.has_frame
                ):
                    return None
                packet = result.packet
                if len(packet) != result.size:
                    raise RuntimeError('PHY RX packet size changed')
                # Check CRC with this connection's CRCInit (Vol 6, Part B, 3.1.1).
                # accept_bad_crc lets LL observe a failed reception without trusting its
                # ACK.
                valid_crc = result.crc_ok and packet[-PDU_CRC_SIZE:] == crc24(
                    packet[:-PDU_CRC_SIZE], crc_init
                )
                received = Received(
                    packet[:-PDU_CRC_SIZE],
                    result.rssi_dbm,
                    result.address_us - (phy.address_us - 1),
                    result.last_us + 1,
                    valid_crc,
                    phy,
                    coding,
                )
                self._capture_receive(channel, access_address, packet, received)
                return received if valid_crc or accept_bad_crc else None
            finally:
                self.switch.complete(
                    channel,
                    phy,
                    transmit=False,
                    end_us=min(self.now_us + 1, abort, connection.abort_us),
                )

    def _capture_receive(
        self, channel: int, address: int, packet: bytes, received: Received
    ) -> None:
        if self.on_air_packet is not None:
            self.on_air_packet(
                AirPacket(
                    received.start_us,
                    channel,
                    address,
                    received.phy,
                    received.coding,
                    packet,
                    rssi=received.rssi,
                    crc_valid=received.valid_crc,
                )
            )


class _ControllerClock:
    """Software timers share the radio's identity and time, not another PHY device."""

    def __init__(self, radio: BabbleSimRadio):
        self.radio = radio

    @property
    def now_us(self) -> int:
        return self.radio.now_us

    def advance_to_us(self, target_us: int) -> int:
        self.radio._connection().wait_sync(target_us, BSIM_IO_TIMEOUT_SECONDS)
        self.radio.now_us = target_us
        return target_us
