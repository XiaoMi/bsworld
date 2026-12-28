# Adapted for the independent BSController package.
# Copyright 2021-2022 Google LLC
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


"""HCI ACL and ISO data packet codecs."""

from __future__ import annotations

import dataclasses
import struct

from bscontroller.colors import color
from bscontroller.errors import InvalidPacketError

from .codec import HCI_Packet, InvalidIsoDataError
from .constants import HCI_ACL_DATA_PACKET, HCI_ISO_DATA_PACKET


@dataclasses.dataclass
class HCI_AclDataPacket(HCI_Packet):
    '''
    See Bluetooth spec @ 5.4.2 HCI ACL Data Packets
    '''

    hci_packet_type = HCI_ACL_DATA_PACKET

    connection_handle: int
    pb_flag: int
    bc_flag: int
    data_total_length: int
    data: bytes

    @classmethod
    def from_bytes(cls, packet: bytes) -> HCI_AclDataPacket:
        # Read the header
        h, data_total_length = struct.unpack_from('<HH', packet, 1)
        connection_handle = h & 0xFFF
        pb_flag = (h >> 12) & 3
        bc_flag = (h >> 14) & 3
        data = packet[5:]
        if len(data) != data_total_length:
            raise InvalidPacketError(
                f'invalid packet length {len(data)} != {data_total_length}'
            )
        return cls(
            connection_handle=connection_handle,
            pb_flag=pb_flag,
            bc_flag=bc_flag,
            data_total_length=data_total_length,
            data=data,
        )

    def __bytes__(self) -> bytes:
        h = (self.pb_flag << 12) | (self.bc_flag << 14) | self.connection_handle
        return (
            struct.pack('<BHH', HCI_ACL_DATA_PACKET, h, self.data_total_length)
            + self.data
        )

    def __str__(self) -> str:
        return (
            f'{color("ACL", "blue")}: '
            f'handle=0x{self.connection_handle:04x}, '
            f'pb={self.pb_flag}, bc={self.bc_flag}, '
            f'data_total_length={self.data_total_length}, '
            f'data={self.data.hex()}'
        )


# -----------------------------------------------------------------------------


@dataclasses.dataclass
class HCI_IsoDataPacket(HCI_Packet):
    '''
    See Bluetooth spec @ 5.4.5 HCI ISO Data Packets
    '''

    hci_packet_type = HCI_ISO_DATA_PACKET

    connection_handle: int
    data_total_length: int
    iso_sdu_fragment: bytes
    pb_flag: int
    ts_flag: int = 0
    time_stamp: int | None = None
    packet_sequence_number: int | None = None
    iso_sdu_length: int | None = None
    packet_status_flag: int | None = None

    def __post_init__(self) -> None:
        self.ts_flag = self.time_stamp is not None

    @classmethod
    def from_bytes(cls, packet: bytes) -> HCI_IsoDataPacket:
        time_stamp: int | None = None
        packet_sequence_number: int | None = None
        iso_sdu_length: int | None = None
        packet_status_flag: int | None = None

        pos = 1
        if len(packet) < pos + 4:
            raise InvalidPacketError(f'ISO data packet too short: {len(packet)} bytes')
        pdu_info, data_total_length = struct.unpack_from('<HH', packet, pos)
        data_total_length &= 0x3FFF
        if len(packet) != 5 + data_total_length:
            raise InvalidPacketError('ISO data packet length mismatch')
        connection_handle = pdu_info & 0xFFF
        pb_flag = (pdu_info >> 12) & 0b11
        ts_flag = (pdu_info >> 14) & 0b01
        pos += 4

        # pb_flag in (0b00, 0b10) but faster
        should_include_sdu_info = not (pb_flag & 0b01)

        if ts_flag:
            if not should_include_sdu_info:
                raise InvalidIsoDataError(
                    f'ISO handle 0x{connection_handle:04X}: timestamp with PB={pb_flag}'
                )
            if len(packet) < pos + 4:
                raise InvalidIsoDataError(
                    f'ISO handle 0x{connection_handle:04X}: truncated timestamp'
                )
            time_stamp, *_ = struct.unpack_from('<I', packet, pos)
            pos += 4

        if should_include_sdu_info:
            if len(packet) < pos + 4:
                raise InvalidIsoDataError(
                    f'ISO handle 0x{connection_handle:04X}: truncated SDU info'
                )
            packet_sequence_number, sdu_info = struct.unpack_from('<HH', packet, pos)
            iso_sdu_length = sdu_info & 0xFFF
            packet_status_flag = (sdu_info >> 14) & 0b11
            pos += 4

        iso_sdu_fragment = packet[pos:]
        return cls(
            connection_handle=connection_handle,
            pb_flag=pb_flag,
            ts_flag=ts_flag,
            data_total_length=data_total_length,
            time_stamp=time_stamp,
            packet_sequence_number=packet_sequence_number,
            iso_sdu_length=iso_sdu_length,
            packet_status_flag=packet_status_flag,
            iso_sdu_fragment=iso_sdu_fragment,
        )

    def __bytes__(self) -> bytes:
        fmt = '<BHH'
        args = [
            HCI_ISO_DATA_PACKET,
            self.ts_flag << 14 | self.pb_flag << 12 | self.connection_handle,
            self.data_total_length,
        ]
        if self.time_stamp is not None:
            fmt += 'I'
            args.append(self.time_stamp)
        if (
            self.packet_sequence_number is not None
            and self.iso_sdu_length is not None
            and self.packet_status_flag is not None
        ):
            fmt += 'HH'
            args += [
                self.packet_sequence_number,
                self.iso_sdu_length | self.packet_status_flag << 14,
            ]
        return struct.pack(fmt, *args) + self.iso_sdu_fragment

    def __str__(self) -> str:
        result = (
            f'{color("ISO", "blue")}: '
            f'handle=0x{self.connection_handle:04x}, '
            f'pb={self.pb_flag}, '
            f'data_total_length={self.data_total_length}'
        )

        if self.ts_flag:
            result += f', time_stamp={self.time_stamp}'

        if self.pb_flag in (0b00, 0b10):
            result += (
                ', '
                f'packet_sequence_number={self.packet_sequence_number}, '
                f'ps={self.packet_status_flag}, '
                f'sdu_fragment={self.iso_sdu_fragment.hex()}'
            )

        return result


HCI_Packet.packet_classes[HCI_ACL_DATA_PACKET] = HCI_AclDataPacket
HCI_Packet.packet_classes[HCI_ISO_DATA_PACKET] = HCI_IsoDataPacket

__all__ = [
    'HCI_AclDataPacket',
    'HCI_IsoDataPacket',
]
