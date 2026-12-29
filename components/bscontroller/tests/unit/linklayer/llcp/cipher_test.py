# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""AES-CCM packet cipher vectors and nonce limits (Core Vol 6, Part E, 1-2).

Pure functions, independent of any procedure: published sample data, header
masking, per-direction counters and exhaustion. These tests drive
``PacketCipher``/``PacketSecurity`` directly and do not use the LLCP harness.
"""

import pytest
from cryptography.exceptions import InvalidTag

from bscontroller.linklayer import LlId
from bscontroller.linklayer.packet_security import PacketCipher, PacketSecurity
from tests.unit.linklayer.llcp.harness import ControlOpcode

# Vol 6, Part C, 1: sample session key and IV.
KEY = bytes.fromhex('99AD1B5226A37E3E058E3B8E27C2C666')
IV = bytes.fromhex('24ABDCBABEBAAFDE')
COUNTER_LIMIT = 1 << 39


@pytest.mark.parametrize(
    'central,expected', [(True, '9FCDA7F448'), (False, 'A34C13A415')]
)
def test_start_encryption_sample_vector(central, expected):
    """Encrypting LL_START_ENC_RSP matches the Core sample vector (Vol 6, Part C, 1)."""
    cipher = PacketCipher(KEY, IV, central=central)
    assert cipher.encrypt(
        LlId.CONTROL, bytes([ControlOpcode.LL_START_ENC_RSP])
    ) == bytes.fromhex(expected)


def test_header_nesn_sn_md_are_masked_and_duplicate_reuses_counter():
    """NESN/SN/MD are excluded from the MIC and a retransmission reuses the counter."""
    tx = PacketCipher(KEY, IV, central=True)
    rx = PacketCipher(KEY, IV, central=False)
    wire = tx.encrypt(LlId.START, b'encrypted payload')
    assert rx.decrypt(LlId.START, wire, duplicate=False) == b'encrypted payload'
    assert rx.decrypt(LlId.START | 0x1C, wire, duplicate=True) == b'encrypted payload'
    assert rx.rx_counter == tx.tx_counter == 1
    # LLID is authenticated.
    with pytest.raises(InvalidTag):
        rx.decrypt(LlId.CONTINUATION, wire, duplicate=True)


def test_direction_bit_separates_nonces():
    """The nonce direction bit prevents a same-direction receiver from decrypting."""
    central = PacketCipher(KEY, IV, central=True)
    wire = central.encrypt(LlId.START, b'x')
    # A receiver expecting the same direction cannot authenticate it.
    with pytest.raises(InvalidTag):
        PacketCipher(KEY, IV, central=True).decrypt(LlId.START, wire, duplicate=False)


def test_empty_pdus_have_no_mic_or_counter():
    """An empty PDU is passed through without a MIC and without counting."""
    cipher = PacketCipher(KEY, IV, central=True)
    assert cipher.encrypt(LlId.CONTINUATION, b'') == b''
    assert cipher.decrypt(LlId.CONTINUATION, b'', duplicate=False) == b''
    assert cipher.tx_counter == cipher.rx_counter == 0


@pytest.mark.parametrize('size', [1, 4])
def test_payload_without_room_for_mic_is_invalid(size):
    """A ciphertext too short to hold a MIC is rejected."""
    with pytest.raises(InvalidTag, match='payload and MIC'):
        PacketCipher(KEY, IV, central=False).decrypt(
            LlId.START, bytes(size), duplicate=False
        )


def test_counter_exhaustion_never_reuses_a_nonce():
    """The last nonce is usable, then further traffic raises OverflowError."""
    sender = PacketCipher(KEY, IV, central=True)
    receiver = PacketCipher(KEY, IV, central=False)
    sender.tx_counter = receiver.rx_counter = COUNTER_LIMIT - 1
    wire = sender.encrypt(LlId.START, b'last')
    assert receiver.decrypt(LlId.START, wire, duplicate=False) == b'last'
    assert receiver.decrypt(LlId.START, wire, duplicate=True) == b'last'
    with pytest.raises(OverflowError):
        sender.encrypt(LlId.START, b'overflow')
    with pytest.raises(OverflowError):
        receiver.decrypt(LlId.START, wire, duplicate=False)


@pytest.mark.parametrize('counter', [-1, COUNTER_LIMIT])
def test_nonce_rejects_out_of_range_counter(counter):
    """Building a nonce outside the 39-bit range is refused."""
    with pytest.raises(OverflowError):
        PacketCipher(KEY, IV, central=True).nonce(counter, True)


@pytest.mark.parametrize('key,iv', [(bytes(24), IV), (KEY, bytes(7))])
def test_cipher_rejects_non_le_key_or_iv(key, iv):
    """A wrong-sized key or IV is rejected at construction."""
    with pytest.raises(ValueError, match='128-bit key'):
        PacketCipher(key, iv, central=True)


def test_packet_security_encrypts_only_when_enabled():
    """PacketSecurity passes plaintext through until transmit encryption is on."""
    security = PacketSecurity(PacketCipher(KEY, IV, central=True))
    assert security.encrypt(LlId.START, b'plain') == b'plain'
    security.tx_enabled = True
    assert security.encrypt(LlId.START, b'plain') != b'plain'
    assert security.cipher.tx_counter == 1
