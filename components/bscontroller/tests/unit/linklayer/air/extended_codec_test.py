# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Extended advertising fragmentation and airtime budgets (Core Vol 6, Part B,
2.3.4, 4.4.2.2.2). Pure functions, independent of any role.

Invariants:
    - ``fragments`` splits AdvData into AUX_ADV_IND/AUX_CHAIN_IND PDUs that
      preserve the bytes, keep one ADI, carry the address only in the first PDU,
      and chain with T_MAFS-spaced, 30 us-quantized AuxPtr offsets.
    - A connectable AUX_ADV_IND must carry all its data in one PDU.
    - ``data_capacity`` reflects the actual extended-header fields in use.
    - ``advertising_time_us`` bounds the airtime of the primary PDUs plus chain.

These are the pure codec helpers behind the on-air layout checked with the live
role in ``extended_advertising_test.py`` and ``extended_scanning_test.py``; this
file needs no harness.
"""

import pytest

from bscontroller import hci
from bscontroller.hci import HCI_LE_ADV_DATA_SIZE_MAX
from bscontroller.linklayer import (
    LL_DATA_CHANNEL_MAP_ALL,
    LL_MAFS_US,
    PDU_ADV_ADDRESS_SIZE,
    AdvertisingMode,
)
from bscontroller.linklayer.advertiser import (
    periodic_transmit_window,
    subevent_transmit_window,
)
from bscontroller.linklayer.advertising_event import (
    advertising_event_time_us,
    advertising_time_us,
    fragments,
)
from bscontroller.linklayer.advertising_pdu import ExtendedPdu
from bscontroller.linklayer.discovery import Advertising
from bscontroller.linklayer.pawr import PawrAdvertiser, PawrTiming, SubeventData
from bscontroller.radio.base import Phy

ADDRESS = bytes(PDU_ADV_ADDRESS_SIZE)


@pytest.mark.parametrize(
    'phy,size',
    [
        (Phy.LE_1M, 0),
        (Phy.LE_1M, 245),
        (Phy.LE_1M, 246),
        (Phy.LE_1M, HCI_LE_ADV_DATA_SIZE_MAX),
        (Phy.LE_2M, 246),
        (Phy.LE_CODED, HCI_LE_ADV_DATA_SIZE_MAX),
    ],
)
def test_fragments_preserve_bytes_and_spacing(phy, size):
    """Verify that ``fragments`` splits AdvData into extended PDUs whose concatenated
    payloads equal the input, that each PDU fits the 255-octet payload limit and keeps
    the ADI, that only the first PDU carries the address, and that every AuxPtr targets
    the given channel and PHY with a 30 us-quantized offset of at least the PDU airtime
    plus T_MAFS (Vol 6, Part B, 2.3.4).
    """
    data = bytes(index % 251 for index in range(size))
    packets = fragments(ExtendedPdu(address=ADDRESS, adi=0x1234), data, 12, phy)
    assert b''.join(packet.data for packet in packets) == data
    for index, packet in enumerate(packets):
        assert len(packet.encode()) <= 257 and packet.adi == 0x1234
        assert packet.address == (ADDRESS if index == 0 else None)
        if packet.aux_ptr:
            assert packet.aux_ptr.phy == phy and packet.aux_ptr.channel == 12
            assert packet.aux_ptr.offset_us % 30 == 0
            assert (
                packet.aux_ptr.offset_us
                >= phy.airtime_us(len(packet.encode())) + LL_MAFS_US
            )
        else:
            assert index == len(packets) - 1


def test_data_limit_is_bounded():
    """Data beyond the maximum AdvData length is rejected (Vol 6, Part B, 2.3.4.9)."""
    with pytest.raises(ValueError, match='exceeds'):
        fragments(ExtendedPdu(), bytes(HCI_LE_ADV_DATA_SIZE_MAX + 1), 12, Phy.LE_1M)


def test_connectable_data_must_fit_one_pdu():
    """Connectable AUX_ADV_IND data must fit a single PDU (Vol 6, Part B, 2.3.4)."""
    first = ExtendedPdu(mode=AdvertisingMode.CONNECTABLE, address=ADDRESS, adi=3)
    (packet,) = fragments(first, bytes(200), 12, Phy.LE_1M)
    assert packet.aux_ptr is None and packet.mode == AdvertisingMode.CONNECTABLE
    with pytest.raises(ValueError, match='connectable'):
        fragments(first, bytes(first.data_capacity() + 1), 12, Phy.LE_1M)


@pytest.mark.parametrize(
    'first,capacity',
    [
        (ExtendedPdu(), 254),
        (ExtendedPdu(address=ADDRESS, adi=1), 245),
        (
            ExtendedPdu(
                mode=AdvertisingMode.CONNECTABLE,
                address=ADDRESS,
                target=ADDRESS,
                adi=1,
                tx_power=0,
            ),
            238,
        ),
    ],
)
def test_capacity_uses_actual_extended_header(first, capacity):
    """Verify that ``data_capacity`` accounts for the AdvA, ADI, TargetA and TxPower
    fields a PDU carries, so that fragmenting exactly ``capacity`` octets fills one
    255-octet PDU, and one extra octet spills into a second PDU for a non-connectable
    set (Vol 6, Part B, 2.3.4.1).
    """
    assert first.data_capacity() == capacity
    (packet,) = fragments(first, bytes(capacity), 12, Phy.LE_1M)
    assert packet.encode()[1] == 255
    if not first.mode:
        packets = fragments(first, bytes(capacity + 1), 12, Phy.LE_1M)
        assert len(packets) == 2 and packets[0].encode()[1] == 255


@pytest.mark.parametrize('phy', list(Phy))
def test_event_budget_covers_primary_packets_and_chain(phy):
    """Verify that ``advertising_time_us`` bounds the airtime of an extended event,
    counting the primary channel PDUs and the auxiliary chain, so that narrowing the
    channel map, dropping the data, or using a bare set each lowers the estimate (Vol 6,
    Part B, 4.4.2.2.2).
    """
    item = Advertising(
        hci.Address('F0:F1:F2:F3:F4:01'),
        handle=0,
        extended=True,
        primary_phy=phy if phy != Phy.LE_2M else Phy.LE_1M,
        secondary_phy=phy,
        data=bytes(HCI_LE_ADV_DATA_SIZE_MAX),
    )
    full = advertising_time_us(item)
    item.channel_map = 1
    assert full >= advertising_time_us(item)
    item.data = b''
    assert full > advertising_time_us(item)
    assert advertising_time_us(Advertising(item.address, handle=0)) == 0


@pytest.mark.parametrize('kind', ['extended', 'periodic', 'pawr'])
def test_reservation_reencodes_only_when_its_layout_changes(kind, monkeypatch):
    """Reuse reservation airtime until the payload or header size changes."""
    item = Advertising(
        hci.Address('F0:F1:F2:F3:F4:01'),
        handle=0,
        extended=True,
        data=bytes(300),
        periodic_data=bytes(300),
        periodic_interval=80,
    )
    if kind == 'pawr':
        item.pawr = PawrTiming(2, 16, 4, 10)
        item.pawr_state = PawrAdvertiser(0x12345678)
        item.pawr_state.data[0] = SubeventData(b'first', 0, 0)

    def duration():
        if kind == 'extended':
            return advertising_event_time_us(item)
        if kind == 'periodic':
            return periodic_transmit_window(item).duration_us
        return subevent_transmit_window(item, False).duration_us

    encode = ExtendedPdu.encode
    encoded = []

    def record(pdu):
        encoded.append(pdu.kind)
        return encode(pdu)

    monkeypatch.setattr(ExtendedPdu, 'encode', record)
    original = duration()
    assert encoded
    encoded.clear()
    item.did += 1
    item.periodic_did += 1
    item.periodic_next_us += 100_000
    item.data[0] = 1
    assert duration() == original
    assert not encoded

    if kind == 'extended':
        item.data.extend(bytes(20))
    elif kind == 'periodic':
        item.periodic_channel_update = (6, LL_DATA_CHANNEL_MAP_ALL)
    else:
        item.pawr_state.data[0] = SubeventData(b'longer subevent', 0, 0)
    assert duration() > original
    assert encoded
