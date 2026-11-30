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
    RxStatus,
    simulation_directory,
)

from bscontroller.radio.base import (
    PHY_1M_BITRATE_BPS,
    PHY_1M_OCTET_TIME_US,
    PHY_2M_BITRATE_BPS,
    PHY_2M_OCTET_TIME_US,
    PHY_CODED_ADDRESS_TIME_US,
    PHY_CODED_FEC1_TIME_US,
    PHY_CODED_S2_FACTOR,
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

# Native packets include the LL header and CRC, but no preamble/Access Address.
BSIM_PACKET_SIZE_MIN = PDU_HEADER_SIZE + PDU_CRC_SIZE
BSIM_PACKET_SIZE_MAX = BSIM_PACKET_SIZE_MIN + PDU_ADV_EXT_PAYLOAD_SIZE_MAX
# LE Coded Coding Indicator wire encodings.
BSIM_CODED_CI_S8 = b'\x00'
BSIM_CODED_CI_S2 = b'\x01'


class BabbleSimRadio:
    """Independent LE endpoint with optional Controller idle/ACK boundaries."""

    def __init__(self, *, switch_time_us: int = RADIO_SWITCH_TIME_US):
        self.connection: PhyConnection | None = None
        self.now_us = 0
        self.switch = RadioSwitch(switch_time_us=switch_time_us)
        self.on_air_packet: Callable[[AirPacket], None] | None = None
        self.tx_filter: Callable[[bytes], bytes] | None = None

    async def connect(self, sim_id: str, dev_id: int) -> None:
        if self.connection is not None:
            raise RuntimeError('radio is already connected')
        connection = PhyConnection(simulation_directory(sim_id), dev_id)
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
                    # Nordic's radio model also splits Coded at TERM1: CI is always
                    # S=8; the prelocked second transaction uses the indicated rate.
                    await self._transmit_coded_part(
                        channel,
                        (
                            BSIM_CODED_CI_S2
                            if coding == PHY_CODED_S2_FACTOR
                            else BSIM_CODED_CI_S8
                        ),
                        start_us,
                        PHY_CODED_FEC1_TIME_US,
                        access_address,
                        PHY_CODED_S8_FACTOR,
                        power_dbm,
                    )
                    await self._transmit_coded_part(
                        channel,
                        packet,
                        start_us + PHY_CODED_FEC1_TIME_US,
                        duration_us - PHY_CODED_FEC1_TIME_US,
                        access_address,
                        coding,
                        power_dbm,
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

    async def _transmit_coded_part(
        self, channel, packet, start, duration, address, coding, power_dbm
    ):
        self.now_us = await self._connection().transmit_frame(
            packet,
            start_us=start,
            end_us=start + duration,
            address=address,
            modulation=Modulation.LE_CODED,
            frequency_mhz=channel_frequency_mhz(channel),
            power_dbm=power_dbm,
            coding=coding,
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
                if phy == Phy.LE_CODED:
                    return await self._receive_coded(
                        channel,
                        start_us,
                        until_us,
                        access_address,
                        crc_init,
                        accept_bad_crc,
                        abort,
                    )
                (
                    packet,
                    size,
                    status,
                    address_us,
                    end_us,
                    rssi_dbm,
                ) = await connection.receive_frame(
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
                    packet_size=(BSIM_PACKET_SIZE_MIN, BSIM_PACKET_SIZE_MAX),
                    on_address=self._set_time,
                )
                self.now_us = end_us
                # Without -crcerr_data, PHY clears packet_size on CRC failure.
                if (
                    end_us >= abort
                    or status not in (RxStatus.OK, RxStatus.CRC_ERROR)
                    or size == 0
                ):
                    return None
                if len(packet) != size:
                    raise RuntimeError('BabbleSim RX packet size changed')
                # Check CRC with this connection's CRCInit (Vol 6, Part B, 3.1.1).
                # accept_bad_crc lets LL observe a failed reception without trusting its
                # ACK.
                valid_crc = status == RxStatus.OK and packet[-PDU_CRC_SIZE:] == crc24(
                    packet[:-PDU_CRC_SIZE], crc_init
                )
                received = Received(
                    # The v1 PHY timestamps the last preamble/address microsecond.
                    packet[:-PDU_CRC_SIZE],
                    rssi_dbm,
                    address_us - (phy.address_us - 1),
                    end_us + 1,
                    valid_crc,
                    phy,
                )
                self._capture_receive(channel, access_address, packet, received)
                return received if valid_crc or accept_bad_crc else None
            finally:
                self.switch.complete(
                    channel, phy, transmit=False, end_us=min(self.now_us + 1, abort)
                )

    async def _receive_coded_part(
        self, channel, start, until, address, coding, prelocked, abort
    ):
        result = await self._connection().receive_frame_v2(
            start_us=start,
            until_us=until,
            deadline_us=abort,
            address=address,
            modulation=Modulation.LE_CODED,
            frequency_mhz=channel_frequency_mhz(channel),
            sync_us=0 if prelocked else PHY_CODED_ADDRESS_TIME_US,
            header_us=PDU_HEADER_SIZE
            * PHY_1M_OCTET_TIME_US
            * (coding if prelocked else 1),
            bitrate=PHY_1M_BITRATE_BPS // coding,
            coding=coding,
            prelocked=prelocked,
            max_packet_size=BSIM_PACKET_SIZE_MAX,
        )
        self.now_us = result.last_us
        return result

    async def _receive_coded(
        self, channel, start, until, address, crc_init, accept_bad_crc, abort
    ):
        first = await self._receive_coded_part(
            channel, start, until, address, PHY_CODED_S8_FACTOR, False, abort
        )
        ci = first.packet
        address_end_us = first.address_us
        ci_end_us = first.last_us
        if (
            first.status != RxStatus.OK
            or ci_end_us + 1 >= abort
            or ci not in (BSIM_CODED_CI_S8, BSIM_CODED_CI_S2)
        ):
            return None
        coding = PHY_CODED_S2_FACTOR if ci == BSIM_CODED_CI_S2 else PHY_CODED_S8_FACTOR
        result = await self._receive_coded_part(
            channel, ci_end_us + 1, until, address, coding, True, abort
        )
        packet, size, status, _, end, rssi_dbm = result
        if (
            end >= abort
            or status not in (RxStatus.OK, RxStatus.CRC_ERROR)
            or size < BSIM_PACKET_SIZE_MIN
            or size != len(packet)
        ):
            return None
        valid = status == RxStatus.OK and packet[-PDU_CRC_SIZE:] == crc24(
            packet[:-PDU_CRC_SIZE], crc_init
        )
        received = Received(
            packet[:-PDU_CRC_SIZE],
            rssi_dbm,
            address_end_us - (PHY_CODED_ADDRESS_TIME_US - 1),
            end + 1,
            valid,
            Phy.LE_CODED,
            coding,
        )
        self._capture_receive(channel, address, packet, received)
        return received if valid or accept_bad_crc else None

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
