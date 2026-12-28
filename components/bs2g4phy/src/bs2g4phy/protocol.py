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
# Abort reevaluation (bs_pc_2G4_types.h): at a request's recheck time the PHY
# sends ABORT_REEVAL and waits for ABORT_REEVAL_RESPONSE with a new ABORT.
ABORT = struct.Struct('=QQ')
ABORT_REEVAL, ABORT_REEVAL_RESPONSE = 0x101, 0x15
RX_REQUEST, RX_CONTINUE, RX_STOP = 0x11, 0x12, 0x13
RX_ADDRESS, RX_END = 0x102, 0x103
TX_V2_REQUEST = 0x22
RX_V2_REQUEST, RX_V2_CONTINUE, RX_V2_ADDRESS, RX_V2_END = 0x31, 0x16, 0x112, 0x113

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
    LE_1M = 0x10
    LE_2M = 0x20
    LE_CODED = 0x50


# Native RX status values from bs_pc_2G4_types.h.
class RxStatus(IntEnum):
    OK = 1
    CRC_ERROR = 2
    HEADER_ERROR = 3
    NO_SYNC = 4
    # Address acquired; reception is still in progress.
    IN_PROGRESS = 5


__all__ = [
    'ABORT',
    'ABORT_REEVAL',
    'ABORT_REEVAL_RESPONSE',
    'BSIM_CONNECT_RETRY_SECONDS',
    'BSIM_CONNECT_TIMEOUT_SECONDS',
    'BSIM_FREQUENCY_BASE_MHZ',
    'BSIM_FREQUENCY_SCALE',
    'BSIM_IO_TIMEOUT_SECONDS',
    'BSIM_POWER_SCALE',
    'BSIM_PROC_START_TIME_INDEX',
    'BSIM_RSSI_SCALE',
    'BSIM_RX_ERROR_THRESHOLD_MAX',
    'BSIM_RX_FORCED_DURATION_FOLLOW_TX',
    'BSIM_RX_SYNC_THRESHOLD',
    'DISCONNECT',
    'HEADER',
    'Modulation',
    'NEVER',
    'RX',
    'RX_ADDRESS',
    'RX_CONTINUE',
    'RX_DONE',
    'RX_END',
    'RX_REQUEST',
    'RX_STOP',
    'RX_V2',
    'RX_V2_ADDRESS',
    'RX_V2_CONTINUE',
    'RX_V2_DONE',
    'RX_V2_END',
    'RX_V2_REQUEST',
    'RxStatus',
    'TIME',
    'TX',
    'TX_END',
    'TX_REQUEST',
    'TX_V2',
    'TX_V2_REQUEST',
    'WAIT',
    'WAIT_END',
]
