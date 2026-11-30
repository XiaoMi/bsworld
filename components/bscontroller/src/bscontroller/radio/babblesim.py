# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Bluetooth LE radio endpoint for the BabbleSim 2.4 GHz PHY.

Maps Bluetooth radio operations to PHY transactions.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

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
    Phy,
    RadioSwitch,
    Received,
    channel_frequency_mhz,
)
from bscontroller.radio.packet import (
    PDU_ADV_ACCESS_ADDRESS,
    PDU_ADV_CRC_INIT,
    PDU_ADV_EXT_PAYLOAD_SIZE_MAX,
    PDU_CRC_SIZE,
    PDU_HEADER_SIZE,
    crc24,
)

if TYPE_CHECKING:
    from bscontroller.runtime.event_loop import ControllerEventLoop

# LL frame bounds include the PDU header and CRC.
LE_PACKET_SIZE_MIN = PDU_HEADER_SIZE + PDU_CRC_SIZE
LE_PACKET_SIZE_MAX = LE_PACKET_SIZE_MIN + PDU_ADV_EXT_PAYLOAD_SIZE_MAX


class BabbleSimRadio:
    """Independent LE endpoint with optional Controller idle/ACK boundaries."""

    def __init__(self, *, switch_time_us: int = RADIO_SWITCH_TIME_US):
        self.connection: PhyConnection | None = None
        self.now_us = 0
        self.switch = RadioSwitch(switch_time_us=switch_time_us)
        self.on_air_packet: Callable[[AirPacket], None] | None = None
        self.tx_filter: Callable[[bytes], bytes] | None = None

    async def connect(self, endpoint: PhyEndpoint) -> None:
        if self.connection is not None:
            raise RuntimeError('radio is already connected')
        connection = endpoint.connection()
        await connection.connect()
        self.connection = connection
        self.now_us = 0
        self.switch = RadioSwitch(switch_time_us=self.switch.switch_time_us)

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def _connection(self) -> PhyConnection:
        if self.connection is None:
            raise RuntimeError('radio is not connected')
        return self.connection

    def bind_loop(self, loop: ControllerEventLoop) -> None:
        self._connection().request_gate = loop
        loop.bind_clock(_ControllerClock(self))

    async def synchronize(self) -> None:
        """Acquire the PHY grant at the current time without advancing it."""
        self.now_us = await self._connection().wait(self.now_us)

    @staticmethod
    def _modulation(phy: Phy) -> Modulation:
        return {
            Phy.LE_1M: Modulation.LE_1M,
            Phy.LE_2M: Modulation.LE_2M,
            Phy.LE_CODED: Modulation.LE_CODED,
        }[Phy(phy)]

    async def advance_to_us(self, target_us: int) -> int:
        if not 0 <= target_us < NEVER:
            raise ValueError('target must be a finite uint64 time')
        if target_us > self.now_us:
            self.now_us = await self._connection().wait(target_us)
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
    ) -> int:
        # Apply the device's test condition once, before CRC, coding and capture.
        if self.tx_filter is not None:
            pdu = self.tx_filter(pdu)
        return await self.transmit_frame(
            channel,
            pdu + crc24(pdu, crc_init),
            start_us=start_us,
            access_address=access_address,
            phy=phy,
            coding=coding,
            power_dbm=power_dbm,
            crc_valid=True,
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
    ) -> int:
        """Transmit an LL PDU with its supplied CRC using the selected LE PHY."""
        phy = Phy(phy)
        duration_us = phy.airtime_us(len(packet) - PDU_CRC_SIZE, coding)
        if not RADIO_TX_POWER_MIN_DBM <= power_dbm <= RADIO_TX_POWER_MAX_DBM:
            raise ValueError('invalid LE transmit power')
        ready_us = self.earliest_start_us(channel, phy, transmit=True)
        start_us = ready_us if start_us is None else start_us
        if start_us < ready_us:
            raise ValueError('transmission starts before the radio is ready')
        connection = self._connection()
        async with connection.request(start_us):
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
    ) -> Received | None:
        phy = Phy(phy)
        abort = NEVER if deadline_us is None else deadline_us
        until_us = min(until_us, abort)
        start_us = self.now_us + 1 if start_us is None else start_us
        if start_us <= self.now_us:
            raise ValueError('reception must start after the current PHY time')
        start_us = max(start_us, self.earliest_start_us(channel, phy, transmit=False))
        if start_us >= until_us:
            # Switching consumed this search window. Advance to its end so the
            # scheduler does not retry an already elapsed activity.
            await self.advance_to_us(until_us)
            return None
        connection = self._connection()
        async with connection.request(start_us):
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
                if result.last_us >= abort or not result.has_frame:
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
                    channel, phy, transmit=False, end_us=min(self.now_us + 1, abort)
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
