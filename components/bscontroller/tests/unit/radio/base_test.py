# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""CRC/CSA vectors, reproducible Access Addresses and RF switching arithmetic."""

import asyncio

import pytest

from bscontroller.linklayer import (
    PDU_ADV_EXT_PAYLOAD_SIZE_MAX,
    PDU_HEADER_SIZE,
)
from bscontroller.radio.base import (
    PHY_CODED_S2_FACTOR,
    PHY_CODED_S8_FACTOR,
    Phy,
    RadioSwitch,
    wait_until_us,
)


@pytest.mark.parametrize(
    'phy,coding,duration',
    [
        (Phy.LE_1M, PHY_CODED_S8_FACTOR, 80),
        (Phy.LE_2M, PHY_CODED_S8_FACTOR, 44),
        (Phy.LE_CODED, PHY_CODED_S2_FACTOR, 462),
        (Phy.LE_CODED, PHY_CODED_S8_FACTOR, 720),
    ],
)
def test_empty_data_pdu_airtime(phy, coding, duration):
    """Air time of a header-only PDU matches each PHY and coding (Core Vol 6, Part B,
    2.1, 2.2).
    """
    assert Phy(phy).airtime_us(PDU_HEADER_SIZE, coding) == duration


@pytest.mark.parametrize(
    'size',
    [-1, 0, PDU_HEADER_SIZE - 1, PDU_HEADER_SIZE + PDU_ADV_EXT_PAYLOAD_SIZE_MAX + 1],
)
def test_invalid_airtime_size(size):
    """Air time rejects sizes below the header or above the maximum payload."""
    with pytest.raises(ValueError):
        Phy.LE_1M.airtime_us(size)


@pytest.mark.parametrize(
    'now,channel,phy,transmit,expected',
    [
        (99, 37, Phy.LE_1M, True, 100),
        (149, 37, Phy.LE_1M, True, 150),
        (99, 38, Phy.LE_1M, True, 150),
        (124, 38, Phy.LE_1M, True, 150),
        (249, 38, Phy.LE_1M, True, 250),
        (99, 37, Phy.LE_CODED, True, 150),
        (99, 37, Phy.LE_1M, False, 150),
        (149, 37, Phy.LE_1M, False, 150),
    ],
)
def test_radio_switching_uses_idle_time(now, channel, phy, transmit, expected):
    """Earliest start reuses idle time toward the mandatory switch gap (Core Vol 6, Part
    B, 4.2.1 inter-frame and switching timing).
    """
    switch = RadioSwitch(switch_time_us=50)
    switch.complete(37, Phy.LE_1M, transmit=True, end_us=100)
    assert switch.earliest_start_us(now, channel, phy, transmit=transmit) == expected


def test_first_radio_operation_does_not_require_switching():
    """The very first radio operation starts without a switch gap."""
    assert RadioSwitch().earliest_start_us(0, 37, Phy.LE_1M, transmit=True) == 1


def test_zero_switch_time_allows_raw_tester_to_retune_immediately():
    """A zero switch time lets the radio retune with no gap."""
    switch = RadioSwitch(switch_time_us=0)
    switch.complete(37, Phy.LE_1M, transmit=True, end_us=100)
    assert switch.earliest_start_us(99, 38, Phy.LE_CODED, transmit=False) == 100
    assert switch.earliest_start_us(200, 38, Phy.LE_CODED, transmit=False) == 201


def test_wait_until_reaches_the_target_across_early_grants():
    """Verify ``wait_until_us`` keeps advancing a radio whose ``advance_toward_us``
    stops at the Controller's timers, as ``BabbleSimRadio`` does for the Host's input,
    until the target.
    """

    class Radio:
        now_us = 0
        timers = [300, 700]
        grants = []

        async def advance_toward_us(self, target_us):
            self.now_us = min([target_us, *self.timers])
            self.timers = [timer for timer in self.timers if timer > self.now_us]
            self.grants.append(self.now_us)
            return self.now_us

    radio = Radio()
    assert asyncio.run(wait_until_us(radio, 1000)) == 1000
    assert radio.grants == [300, 700, 1000]


@pytest.mark.parametrize('granted', [0, 1001])
def test_wait_until_rejects_a_grant_outside_its_requested_range(granted):
    class Radio:
        now_us = 0

        async def advance_toward_us(self, target_us):
            self.now_us = granted
            return granted

    with pytest.raises(RuntimeError, match='invalid radio grant'):
        asyncio.run(wait_until_us(Radio(), 1000))
