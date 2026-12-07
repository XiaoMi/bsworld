# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Raw stimuli, decoding and independent LL checks for qualification."""

import struct
from dataclasses import dataclass
from itertools import pairwise

from bscontroller import hci
from bscontroller.linklayer import (
    LL_CHANNEL_ID_BITS,
    LL_CHANNEL_ID_MASK,
    LL_CHANNEL_MAP_SIZE,
    LL_CONN_INTERVAL_UNIT_US,
    LL_CONN_WINDOW_SIZE_MIN,
    LL_CSA2_MAM_MULTIPLIER,
    LL_CSA2_MAM_ROUNDS,
    LL_DATA_CHANNEL_COUNT,
    LL_DATA_CHANNEL_MAP_ALL,
    LL_SCA_PPM,
    PDU_ACCESS_ADDRESS_CODED_LSB_BITS,
    PDU_ACCESS_ADDRESS_CODED_LSB_ONES_MIN,
    PDU_ACCESS_ADDRESS_CODED_TRANSITION_BITS,
    PDU_ACCESS_ADDRESS_CODED_TRANSITIONS_MAX,
    PDU_ACCESS_ADDRESS_SIZE,
    PDU_ADV_ACCESS_ADDRESS,
    PDU_ADV_ADDRESS_SIZE,
    PDU_ADV_ADI_SIZE,
    PDU_ADV_AUX_CHANNEL_MASK,
    PDU_ADV_AUX_OFFSET_UNITS_MASK,
    PDU_ADV_AUX_PTR_SIZE,
    PDU_ADV_CHSEL_MASK,
    PDU_ADV_CONNECT_SCA_SHIFT,
    PDU_ADV_CTE_INFO_SIZE,
    PDU_ADV_EXT_FIELDS_OFFSET,
    PDU_ADV_EXT_HEADER_LENGTH_BITS,
    PDU_ADV_EXT_HEADER_OFFSET,
    PDU_ADV_EXT_HEADER_SIZE_MAX,
    PDU_ADV_EXT_TX_POWER_MASK,
    PDU_ADV_OFFSET_30_RANGE_US,
    PDU_ADV_OFFSET_BITS,
    PDU_ADV_OFFSET_UNIT_30_US,
    PDU_ADV_OFFSET_UNIT_300_US,
    PDU_ADV_OFFSET_VALUE_MASK,
    PDU_ADV_RXADD_MASK,
    PDU_ADV_SYNC_INFO_SIZE,
    PDU_ADV_SYNC_OFFSET_ADJUST_MASK,
    PDU_ADV_SYNC_OFFSET_ADJUST_US,
    PDU_ADV_SYNC_OFFSET_UNITS_MASK,
    PDU_ADV_TX_POWER_SIZE,
    PDU_ADV_TXADD_MASK,
    PDU_ADV_TYPE_MASK,
    PDU_CRC_SIZE,
    PDU_DATA_NESN_MASK,
    PDU_DATA_SN_MASK,
    PDU_HEADER_SIZE,
    AdvertisingMode,
    AdvertisingPduType,
    LlId,
)
from bscontroller.radio.base import (
    PHY_OCTET_BITS,
    Phy,
)
from tests.support import PDU_ADV_EXT_FLAGS_RESERVED_MASK

IUT_ADDRESS = hci.Address('F0:F1:F2:F3:F4:01', hci.AddressType.PUBLIC_DEVICE)


PEER_ADDRESS = hci.Address('C0:11:22:33:44:55', hci.AddressType.RANDOM_DEVICE)


# LL.TS.p28, 4.1.5.2: default lower-tester addresses in the respective roles.
LOWER_CENTRAL_PUBLIC_ADDRESS = hci.Address(
    '12:34:56:78:9A:BC', hci.AddressType.PUBLIC_DEVICE
)


LOWER_PERIPHERAL_PUBLIC_ADDRESS = hci.Address(
    '45:67:89:AB:CD:EF', hci.AddressType.PUBLIC_DEVICE
)


# LL.TS.p28, 4.1.4.1: default data Access Address for an advertising/Peripheral IUT.
LOWER_DATA_ACCESS_ADDRESS = 0x456789AB

# SyncInfo (Core Vol 6, Part B, 2.3.4.6): Offset Base with Offset Units and
# Offset Adjust, Interval, ChM with SCA, AA, CRCInit, PeriodicEventCounter.
SYNC_INFO = struct.Struct('<HH5sI3sH')
# The largest LL_PERIODIC_SYNC_IND syncPacketWindowOffset, with Offset Adjust.
SYNC_OFFSET_MAX_US = (
    PDU_ADV_SYNC_OFFSET_ADJUST_US
    + PDU_ADV_OFFSET_VALUE_MASK * PDU_ADV_OFFSET_UNIT_300_US
)


def check_access_address(value, *, phy=Phy.LE_1M):
    """Independent data Access Address constraints (Core Vol6, PartB,2.1.2)."""
    assert (value ^ PDU_ADV_ACCESS_ADDRESS).bit_count() > 1
    bits = f'{value:0{PDU_ACCESS_ADDRESS_SIZE * PHY_OCTET_BITS}b}'
    assert '0' * 7 not in bits and '1' * 7 not in bits
    assert len(set(value.to_bytes(PDU_ACCESS_ADDRESS_SIZE, 'little'))) > 1
    assert sum(left != right for left, right in pairwise(bits)) <= 24
    assert sum(left != right for left, right in pairwise(bits[:6])) >= 2
    if phy == Phy.LE_CODED:
        assert bits[-PDU_ACCESS_ADDRESS_CODED_LSB_BITS:].count('1') >= (
            PDU_ACCESS_ADDRESS_CODED_LSB_ONES_MIN
        )
        coded = bits[-PDU_ACCESS_ADDRESS_CODED_TRANSITION_BITS:]
        assert sum(left != right for left, right in pairwise(coded)) <= (
            PDU_ACCESS_ADDRESS_CODED_TRANSITIONS_MAX
        )


def adv_pdu(
    kind=AdvertisingPduType.ADV_IND, *, address=PEER_ADDRESS, data=b'test', csa2=False
):
    payload = bytes(address) + data
    return (
        bytes(
            [
                kind
                | int(address.is_random) * PDU_ADV_TXADD_MASK
                | int(csa2) * PDU_ADV_CHSEL_MASK,
                len(payload),
            ]
        )
        + payload
    )


def request_pdu(kind, advertiser=IUT_ADDRESS, *, scanner=PEER_ADDRESS, data=b''):
    payload = bytes(scanner) + bytes(advertiser) + data
    return (
        bytes(
            [
                kind
                | int(scanner.is_random) * PDU_ADV_TXADD_MASK
                | int(advertiser.is_random) * PDU_ADV_RXADD_MASK,
                len(payload),
            ]
        )
        + payload
    )


def ext_pdu(
    *,
    address=None,
    adi=None,
    aux=None,
    sync=None,
    cte=None,
    tx_power=None,
    data=b'',
    mode=AdvertisingMode.NONCONNECTABLE_NONSCANNABLE,
    target=None,
    kind=AdvertisingPduType.ADV_EXT_IND,
    acad=b'',
):
    fields = (
        (1, bytes(address) if address is not None else None),
        (2, bytes(target) if target is not None else None),
        (4, bytes([cte]) if cte is not None else None),
        (8, struct.pack('<H', adi) if adi is not None else None),
        (16, aux),
        (32, sync),
        (
            PDU_ADV_EXT_TX_POWER_MASK,
            struct.pack('<b', tx_power) if tx_power is not None else None,
        ),
    )
    flags = sum(flag for flag, value in fields if value is not None)
    header = (
        bytes([flags])
        + b''.join(value for _, value in fields if value is not None)
        + acad
        if flags or acad
        else b''
    )
    if kind == AdvertisingPduType.ADV_DECISION_IND:
        body = (
            bytes([data[0] | mode << PDU_ADV_EXT_HEADER_LENGTH_BITS])
            + header
            + data[1:]
        )
    else:
        body = (
            bytes([len(header) | mode << PDU_ADV_EXT_HEADER_LENGTH_BITS])
            + header
            + data
        )
    return (
        bytes(
            [
                kind
                | (
                    int(address.is_random) * PDU_ADV_TXADD_MASK
                    if address is not None
                    else 0
                )
                | (
                    int(target.is_random) * PDU_ADV_RXADD_MASK
                    if target is not None
                    else 0
                ),
                len(body),
            ]
        )
        + body
    )


def decode_extended(pdu):
    assert (
        pdu[0] & PDU_ADV_TYPE_MASK
        in (
            AdvertisingPduType.ADV_EXT_IND,
            AdvertisingPduType.ADV_DECISION_IND,
            AdvertisingPduType.AUX_CONNECT_RSP,
        )
        and pdu[1] == len(pdu) - PDU_HEADER_SIZE
    )
    decision = pdu[0] & PDU_ADV_TYPE_MASK == AdvertisingPduType.ADV_DECISION_IND
    if decision:
        flags = pdu[PDU_ADV_EXT_HEADER_OFFSET]
        assert flags & 0x10 and not flags & ~0x59
        length = (
            4
            + (6 if flags & 1 else 0)
            + (2 if flags & 8 else 0)
            + (1 if flags & 64 else 0)
        )
    else:
        length = pdu[PDU_HEADER_SIZE] & PDU_ADV_EXT_HEADER_SIZE_MAX
    end = PDU_ADV_EXT_HEADER_OFFSET + length
    assert end <= len(pdu)
    fields, offset = {}, PDU_ADV_EXT_FIELDS_OFFSET
    if length:
        assert not pdu[PDU_ADV_EXT_HEADER_OFFSET] & PDU_ADV_EXT_FLAGS_RESERVED_MASK
        for flag, name, size in (
            (1, 'address', PDU_ADV_ADDRESS_SIZE),
            (2, 'target', PDU_ADV_ADDRESS_SIZE),
            (4, 'cte', PDU_ADV_CTE_INFO_SIZE),
            (8, 'adi', PDU_ADV_ADI_SIZE),
            (16, 'aux', PDU_ADV_AUX_PTR_SIZE),
            (32, 'sync', PDU_ADV_SYNC_INFO_SIZE),
            (PDU_ADV_EXT_TX_POWER_MASK, 'power', PDU_ADV_TX_POWER_SIZE),
        ):
            if pdu[PDU_ADV_EXT_HEADER_OFFSET] & flag:
                assert offset + size <= end
                fields[name] = pdu[offset : offset + size]
                offset += size
        if offset < end:
            fields['acad'] = pdu[offset:end]
    fields['data'] = (bytes([pdu[PDU_HEADER_SIZE] & 0x3F]) if decision else b'') + pdu[
        end:
    ]
    return fields


def aux_pointer(channel, offset_us, phy=Phy.LE_1M):
    unit = (
        PDU_ADV_OFFSET_UNIT_30_US
        if offset_us < PDU_ADV_OFFSET_30_RANGE_US
        else PDU_ADV_OFFSET_UNIT_300_US
    )
    assert offset_us % unit == 0 and 1 <= offset_us // unit <= PDU_ADV_OFFSET_VALUE_MASK
    return (
        channel
        | (PDU_ADV_AUX_OFFSET_UNITS_MASK if unit == PDU_ADV_OFFSET_UNIT_300_US else 0)
        | (offset_us // unit) << PHY_OCTET_BITS
        | (phy - 1) << (PHY_OCTET_BITS + PDU_ADV_OFFSET_BITS)
    ).to_bytes(PDU_ADV_AUX_PTR_SIZE, 'little')


def decode_aux(data):
    value = int.from_bytes(data, 'little')
    return value & PDU_ADV_AUX_CHANNEL_MASK, (
        (value >> PHY_OCTET_BITS) & PDU_ADV_OFFSET_VALUE_MASK
    ) * (
        PDU_ADV_OFFSET_UNIT_300_US
        if value & PDU_ADV_AUX_OFFSET_UNITS_MASK
        else PDU_ADV_OFFSET_UNIT_30_US
    )


def encode_sync_info(
    delay_us,
    *,
    in_advertising_pdu,
    interval,
    channel_map,
    access_address,
    crc_init,
    counter,
    sca=0,
):
    """SyncInfo of the periodic event ``counter``, ``delay_us`` after the
    reference point (Core Vol 6, Part B, 2.3.4.6).

    Offset Units is 0 below 245,700 us. Offset Adjust comes only with 300-us
    Offset Units, and never ``in_advertising_pdu``: there, an event too far
    for 300-us units gets syncPacketWindowOffset 0, "greater than can be
    represented". LL_PERIODIC_SYNC_IND uses Offset Adjust from 2.4576 s.
    """
    assert delay_us >= PDU_ADV_OFFSET_UNIT_30_US, delay_us
    assert in_advertising_pdu or delay_us <= SYNC_OFFSET_MAX_US, delay_us
    flags = 0
    if delay_us < PDU_ADV_OFFSET_30_RANGE_US:
        unit = PDU_ADV_OFFSET_UNIT_30_US
    elif delay_us < PDU_ADV_SYNC_OFFSET_ADJUST_US:
        flags |= PDU_ADV_SYNC_OFFSET_UNITS_MASK
        unit = PDU_ADV_OFFSET_UNIT_300_US
    elif in_advertising_pdu:
        # Offset Base 0, with Offset Units 0 as for any offset below 245,700 us.
        delay_us, unit = 0, PDU_ADV_OFFSET_UNIT_30_US
    else:
        delay_us -= PDU_ADV_SYNC_OFFSET_ADJUST_US
        flags |= PDU_ADV_SYNC_OFFSET_ADJUST_MASK | PDU_ADV_SYNC_OFFSET_UNITS_MASK
        unit = PDU_ADV_OFFSET_UNIT_300_US
    return SYNC_INFO.pack(
        delay_us // unit | flags,
        interval,
        (channel_map | sca << LL_DATA_CHANNEL_COUNT).to_bytes(5, 'little'),
        access_address,
        crc_init.to_bytes(3, 'little'),
        counter,
    )


@dataclass(frozen=True)
class SyncInfo:
    """A decoded SyncInfo (Core Vol 6, Part B, 2.3.4.6).

    ``delay_us`` is syncPacketWindowOffset; ``unit_us`` its Offset Units.
    """

    delay_us: int
    unit_us: int
    interval: int
    channel_map: int
    sca: int
    access_address: int
    crc_init: int
    counter: int

    @classmethod
    def decode(cls, data):
        offset, interval, channels, aa, crc, counter = SYNC_INFO.unpack(data)
        unit = (
            PDU_ADV_OFFSET_UNIT_300_US
            if offset & PDU_ADV_SYNC_OFFSET_UNITS_MASK
            else PDU_ADV_OFFSET_UNIT_30_US
        )
        delay = (offset & PDU_ADV_OFFSET_VALUE_MASK) * unit
        if offset & PDU_ADV_SYNC_OFFSET_ADJUST_MASK:
            assert unit == PDU_ADV_OFFSET_UNIT_300_US, 'Offset Adjust with 30-us units'
            delay += PDU_ADV_SYNC_OFFSET_ADJUST_US
        channels = int.from_bytes(channels, 'little')
        return cls(
            delay,
            unit,
            interval,
            channels & LL_DATA_CHANNEL_MAP_ALL,
            channels >> LL_DATA_CHANNEL_COUNT,
            aa,
            int.from_bytes(crc, 'little'),
            counter,
        )


@dataclass
class LinkParameters:
    # Fixed lower-tester stimuli, independent of the IUT's random allocator.
    access_address: int = 0x9A328370
    crc_init: int = 0x123456
    window_size: int = LL_CONN_WINDOW_SIZE_MIN
    window_offset: int = 0
    interval: int = 24
    latency: int = 0
    timeout: int = 100
    channel_map: int = LL_DATA_CHANNEL_MAP_ALL
    hop_sca: int = 7

    def encode(self):
        return struct.pack(
            '<I3sBHHHH5sB',
            self.access_address,
            self.crc_init.to_bytes(PDU_CRC_SIZE, 'little'),
            self.window_size,
            self.window_offset,
            self.interval,
            self.latency,
            self.timeout,
            self.channel_map.to_bytes(LL_CHANNEL_MAP_SIZE, 'little'),
            self.hop_sca,
        )

    @classmethod
    def decode(cls, data):
        aa, crc, size, offset, interval, latency, timeout, channels, hop = (
            struct.unpack('<I3sBHHHH5sB', data)
        )
        return cls(
            aa,
            int.from_bytes(crc, 'little'),
            size,
            offset,
            interval,
            latency,
            timeout,
            int.from_bytes(channels, 'little'),
            hop,
        )


def sequence_bits(packet):
    """The SN and NESN of a data channel ``packet``."""
    return (
        int(bool(packet.pdu[0] & PDU_DATA_SN_MASK)),
        int(bool(packet.pdu[0] & PDU_DATA_NESN_MASK)),
    )


def data_pdu(sn, nesn, payload=b'', *, llid=LlId.CONTINUATION):
    """A plaintext data channel PDU with ``sn``, ``nesn`` and ``payload``."""
    return (
        bytes([llid | sn * PDU_DATA_SN_MASK | nesn * PDU_DATA_NESN_MASK, len(payload)])
        + payload
    )


def csa2_mam(value, channel_id):
    value = ((value & 0xAAAA) >> 1) | ((value & 0x5555) << 1)
    value = ((value & 0xCCCC) >> 2) | ((value & 0x3333) << 2)
    value = ((value & 0xF0F0) >> 4) | ((value & 0x0F0F) << 4)
    return (LL_CSA2_MAM_MULTIPLIER * value + channel_id) & LL_CHANNEL_ID_MASK


def csa2_prn(counter, aa):
    # Independent octet permutation form of the Core channel-selection algorithm.
    channel_id = (aa >> LL_CHANNEL_ID_BITS) ^ (aa & LL_CHANNEL_ID_MASK)
    value = counter ^ channel_id
    for _ in range(LL_CSA2_MAM_ROUNDS):
        value = csa2_mam(value, channel_id)
    return channel_id, value


def csa2_channel(counter, aa, channel_map):
    channel_id, value = csa2_prn(counter, aa)
    value ^= channel_id
    channel = value % LL_DATA_CHANNEL_COUNT
    enabled = [
        index for index in range(LL_DATA_CHANNEL_COUNT) if channel_map & (1 << index)
    ]
    return (
        channel
        if channel in enabled
        else enabled[len(enabled) * value // (LL_CHANNEL_ID_MASK + 1)]
    )


# The Lower Tester's own CRC, airtime and window-widening arithmetic: a value
# the IUT gets wrong does not cancel out against the Lower Tester's.

# Core Vol 6, Part B, 3.1.1: x^24 + x^10 + x^9 + x^6 + x^4 + x^3 + x + 1, as the
# taps of LFSR positions 0..23 (Figure 3.4), without x^24.
CRC_TAPS = 1 << 10 | 1 << 9 | 1 << 6 | 1 << 4 | 1 << 3 | 1 << 1 | 1
CRC_BITS = 24
CRC_MASK = (1 << CRC_BITS) - 1


def _shift_octet(state, octet):
    """Shift the LFSR by one octet, least significant bit first."""
    for bit in range(8):
        feedback = ((octet >> bit) & 1) ^ (state >> (CRC_BITS - 1))
        state = (state << 1) & CRC_MASK
        if feedback:
            state ^= CRC_TAPS
    return state


# Over one octet, the LFSR feeds back input bit k xor position 23 - k: what an
# octet of such feedback bits adds to the shifted state.
_CRC_TABLE = tuple(_shift_octet(0, value) for value in range(256))
_REVERSED = tuple(int(f'{value:08b}'[::-1], 2) for value in range(256))


def crc24(pdu, crc_init):
    """The CRC of ``pdu``, as the octets sent after it (Core Vol 6, Part B, 3.1.1).

    The LFSR is preset with CRCInit, its bit 0 in position 0, and takes each
    PDU octet least significant bit first. The CRC goes on air from position
    23 to position 0; the air sends each octet least significant bit first.
    """
    state = crc_init
    for octet in pdu:
        feedback = octet ^ _REVERSED[state >> (CRC_BITS - 8)]
        state = (state << 8) & CRC_MASK ^ _CRC_TABLE[feedback]
    sent = [(state >> position) & 1 for position in reversed(range(CRC_BITS))]
    return bytes(
        sum(bit << index for index, bit in enumerate(sent[start : start + 8]))
        for start in range(0, CRC_BITS, 8)
    )


# Core Vol 6, Part B, 2.1 and 2.2: packet fields in octets and their airtime.
PREAMBLE_OCTETS = {Phy.LE_1M: 1, Phy.LE_2M: 2}
OCTET_US = {Phy.LE_1M: 8, Phy.LE_2M: 4}
ACCESS_ADDRESS_OCTETS = 4
CRC_OCTETS = 3
# LE Coded FEC block 1 at S=8: 80-us preamble, 256-us Access Address, 16-us
# Coding Indicator and 24-us TERM1. FEC block 2 sends the PDU, CRC and the
# 3-bit TERM2 with S=2 or S=8 symbols per bit, 1 us each.
CODED_FEC_BLOCK_1_US = 80 + 256 + 16 + 24
CODED_TERM2_BITS = 3
CODED_SYMBOLS_PER_BIT = (2, 8)


def airtime_us(phy, pdu_octets, coding=8):
    """Airtime from the preamble to the end of the CRC, or of TERM2 on LE
    Coded, of a ``pdu_octets``-octet PDU (header and payload, without the CRC).

    ``coding`` is the LE Coded S=2 or S=8 of FEC block 2; the other PHYs
    ignore it.
    """
    if phy == Phy.LE_CODED:
        assert coding in CODED_SYMBOLS_PER_BIT, coding
        return CODED_FEC_BLOCK_1_US + coding * (
            (pdu_octets + CRC_OCTETS) * 8 + CODED_TERM2_BITS
        )
    return OCTET_US[phy] * (
        PREAMBLE_OCTETS[phy] + ACCESS_ADDRESS_OCTETS + pdu_octets + CRC_OCTETS
    )


# Core Vol 6, Part B, 4.2.4: window-widening jitter J of the sleep clock and of
# the active clock.
SLEEP_CLOCK_JITTER_US = 16
ACTIVE_CLOCK_JITTER_US = 2
# IXIT: the IUT's declared sleep clock accuracy, in ppm.
IXIT_IUT_SCA_PPM = 50


def window_widening(elapsed_us, ppm, *, round_up=True, active=False):
    """Core Vol 6, Part B, 4.2.4: ``ppm`` (the clock accuracies the window allows
    for) of ``elapsed_us``, plus J: 16 us for the sleep clock, or 2 us with
    ``active``. ``round_up`` rounds the drift up to the next microsecond;
    otherwise it rounds down.
    """
    drift = elapsed_us * ppm
    drift = -(-drift // 1_000_000) if round_up else drift // 1_000_000
    return drift + (ACTIVE_CLOCK_JITTER_US if active else SLEEP_CLOCK_JITTER_US)


def central_first_window(
    parameters, anchor, *, window_delay_us=LL_CONN_INTERVAL_UNIT_US
):
    """Inclusive integer-us bounds from LL.TS.p28 Section 4.3.4's formula."""
    delay = window_delay_us + parameters.window_offset * LL_CONN_INTERVAL_UNIT_US
    size = parameters.window_size * LL_CONN_INTERVAL_UNIT_US
    ppm = LL_SCA_PPM[parameters.hop_sca >> PDU_ADV_CONNECT_SCA_SHIFT] + IXIT_IUT_SCA_PPM
    return (
        anchor - window_widening(delay, ppm, round_up=False),
        anchor + size + window_widening(delay + size, ppm, round_up=False),
    )
