# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Decision groups, field presence and masked tests (Vol 4, Part E, 7.8.145)."""

from types import SimpleNamespace

import pytest

from bscontroller.address import Address
from bscontroller.linklayer.advertising_pdu import ExtendedPdu
from bscontroller.linklayer.decision import DecisionProgram


def _decision_pdu(*, data, **values):
    return ExtendedPdu(data=data[1:], decision_flags=data[0], **values)


@pytest.fixture
def program():
    return DecisionProgram(
        SimpleNamespace(
            accept_list=set(), privacy=SimpleNamespace(identity=lambda address: address)
        )
    )


def test_no_program_and_atomic_rejection(program):
    """No program rejects decision PDUs and a bad update keeps the old program (Vol 4,
    Part E, 7.8.145).
    """
    pdu = _decision_pdu(data=b'\0\x42')
    assert not program.accepts(pdu, -40)
    assert program.configure([3], [6], [b'\1' + bytes(15)]) == 0
    assert program.accepts(pdu, -40)
    committed = program.tests
    for flags, fields, parameters in [
        ([], [], []),
        ([2], [6], [bytes(16)]),
        ([3] * 9, [6] * 9, [bytes(16)] * 9),
    ]:
        assert program.configure(flags, fields, parameters) != 0
        assert program.tests is committed
        assert program.accepts(pdu, -40)


@pytest.mark.parametrize('flags', range(1, 16, 2))
@pytest.mark.parametrize(
    'data,outcome_bit', [(b'\0\x42', 2), (b'\0\x43', 4), (b'\0', 8)]
)
def test_match_failure_and_absence_flags(program, flags, data, outcome_bit):
    """Pass-if-match, pass-if-not-match and pass-if-absent act independently (Vol 4,
    Part E, 7.8.145).
    """
    parameters = b'\xff' + bytes(7) + b'\x42' + bytes(7)
    program.configure([flags], [17], [parameters])
    assert program.accepts(_decision_pdu(data=data), -40) == bool(flags & outcome_bit)


def test_groups_are_and_then_or(program):
    """Tests within a group are ANDed and groups are ORed (Vol 4, Part E, 7.8.145)."""
    # First group requires nonconnectable mode AND an impossible RSSI;
    # second group accepts a matching single arbitrary byte.
    parameters = [
        b'\1' + bytes(15),
        bytes([10, 20]) + bytes(14),
        b'\xff' + bytes(7) + b'\x42' + bytes(7),
    ]
    assert program.configure([3, 2, 3], [6, 7, 17], parameters) == 0
    assert program.accepts(_decision_pdu(data=b'\0\x42'), -40)
    assert not program.accepts(_decision_pdu(data=b'\0\x43'), -40)
    assert program.accepts(_decision_pdu(data=b'\0\x43'), 15)


@pytest.mark.parametrize(
    'field,low,high,tx_power', [(7, -50, -40, None), (8, 40, 50, 0)]
)
def test_inclusive_signal_bounds(program, field, low, high, tx_power):
    """RSSI and path-loss ranges include both bounds (Vol 4, Part E, 7.8.145)."""
    parameters = bytes([low & 255, high & 255]) + bytes(14)
    program.configure([3], [field], [parameters])
    pdu = _decision_pdu(tx_power=tx_power, data=b'\0')
    assert program.accepts(pdu, -50)
    assert program.accepts(pdu, -40)
    assert not program.accepts(pdu, -51)
    assert not program.accepts(pdu, -39)


@pytest.mark.parametrize(
    'field,length,expected',
    [
        (18, 1, False),
        (18, 2, True),
        (18, 3, False),
        (34, 1, False),
        (34, 2, True),
        (34, 3, True),
        (50, 1, True),
        (50, 2, True),
        (50, 3, False),
    ],
)
def test_arbitrary_length_classes(program, field, length, expected):
    """Arbitrary Data length classes decide whether the field is present (Vol 4, Part E,
    7.8.145).
    """
    program.configure([3], [field], [bytes(16)])
    assert program.accepts(_decision_pdu(data=b'\0' + bytes(length)), -40) == expected


def test_advertiser_filter_accept_list(program):
    """The Advertiser Address test can check the Filter Accept List (Vol 4, Part E,
    7.8.145).
    """
    peer = Address('C0:11:22:33:44:55')
    program.configure([3], [9], [bytes(16)])
    pdu = _decision_pdu(address=bytes(peer), random_address=True, data=b'\0')
    assert not program.accepts(pdu, -40)
    program.link.accept_list.add(peer)
    assert program.accepts(pdu, -40)
    assert not program.accepts(_decision_pdu(data=b'\0'), -40)


def test_core_decision_wire_format():
    """Verify the decision PDU layout where the decision flags occupy the six bits
    normally used by the extended header length (Vol 6, Part B, Fig 2.10). Fixed bytes
    prevent an encoder/decoder pair from hiding the same mistake.
    """
    wire = bytes.fromhex('090b41100a0a00112233445566')
    pdu = ExtendedPdu.decode(wire)
    assert pdu.mode == 1 and pdu.decision_flags == 1
    assert pdu.data == bytes.fromhex('112233445566')
    assert pdu.aux_ptr.channel == 10 and pdu.aux_ptr.offset_us == 300
    assert pdu.data_capacity() == 8
    assert pdu.encode() == wire


@pytest.mark.parametrize(
    'wire',
    [
        '090401100a0a',  # truncated AuxPtr, no tag
        '090b01110a0a00112233445566',  # AdvA flag without six address octets
        '090b01000a0a00112233445566',  # missing mandatory AuxPtr
        '090b01120a0a00112233445566',  # forbidden TargetA
    ],
)
def test_malformed_decision_wire_is_rejected(wire):
    """Malformed decision PDUs fail to decode (Vol 6, Part B, Fig 2.10)."""
    with pytest.raises(ValueError):
        ExtendedPdu.decode(bytes.fromhex(wire))
