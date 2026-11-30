# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BabbleSim base and 2.4 GHz wire definitions."""

import struct
from enum import IntEnum

NEVER = (1 << 64) - 1
HEADER = struct.Struct('=I')
TIME = struct.Struct('=Q')
WAIT, WAIT_END, DISCONNECT = 0x01, 0x81, 0xFFFF

# Wall-clock watchdogs apply only to transport setup and stalled PHY I/O.
BSIM_CONNECT_TIMEOUT_SECONDS = 30.0
BSIM_CONNECT_RETRY_SECONDS = 0.01
BSIM_IO_TIMEOUT_SECONDS = 180.0
# /proc/<pid>/stat field 22 after removing fields 1 and 2 (pid and comm).
BSIM_PROC_START_TIME_INDEX = 19


TX = struct.Struct('=QQQQIHhhH')
RX = struct.Struct('=QIIHhhHHHHIQQ')
RX_DONE = struct.Struct('=HHQQi')
# The v2 extension carries coding rate and the prelocked FEC2 continuation.
TX_V2 = struct.Struct('=QQQQQQQHhhHH')
RX_V2 = struct.Struct('=QQQIIIHhhHHHHHHBBB')
RX_V2_DONE = struct.Struct('=QQQHiHH')
TX_REQUEST, TX_END = 0x02, 0x100
RX_REQUEST, RX_CONTINUE, RX_STOP = 0x11, 0x12, 0x13
RX_ADDRESS, RX_END = 0x102, 0x103
TX_V2_REQUEST = 0x22
RX_V2_REQUEST, RX_V2_CONTINUE, RX_V2_ADDRESS, RX_V2_END = 0x31, 0x16, 0x112, 0x113
RX_STATUS_OK = 1
RX_STATUS_CRC_ERROR = 2
# Native RX status values from bs_pc_2G4_types.h.
RX_STATUS_HEADER_ERROR = 3
RX_STATUS_NO_SYNC = 4
# Address acquired; reception is still in progress.
RX_STATUS_IN_PROGRESS = 5
MODULATION_LE_1M = 0x10
MODULATION_LE_2M = 0x20
MODULATION_LE_CODED = 0x50

# Native 2G4 radio parameters: bs_pc_2G4_types.h.
# Carrier frequency is Q8 MHz relative to 2400 MHz.
BSIM_FREQUENCY_BASE_MHZ = 2400
BSIM_FREQUENCY_SCALE = 1 << 8
# Transmit power uses Q8 dBm; measured RSSI uses Q16 dBm.
BSIM_POWER_SCALE = 1 << 8
BSIM_RSSI_SCALE = 1 << 16
# Receiver model tolerances; these are not Bluetooth protocol bounds.
BSIM_RX_SYNC_THRESHOLD = 2
BSIM_RX_ERROR_THRESHOLD_MAX = 0xFFFF
BSIM_RX_FORCED_DURATION_FOLLOW_TX = 0xFFFFFFFF


class Modulation(IntEnum):
    LE_1M = MODULATION_LE_1M
    LE_2M = MODULATION_LE_2M
    LE_CODED = MODULATION_LE_CODED


class RxStatus(IntEnum):
    OK = RX_STATUS_OK
    CRC_ERROR = RX_STATUS_CRC_ERROR
    HEADER_ERROR = RX_STATUS_HEADER_ERROR
    NO_SYNC = RX_STATUS_NO_SYNC
    IN_PROGRESS = RX_STATUS_IN_PROGRESS
