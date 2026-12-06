# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Deadline behavior of the qualification HCI and air drivers."""

from io import StringIO
from types import SimpleNamespace

import pytest

from bscontroller import hci
from tests.qualification.air_tester import AirTester
from tests.qualification.hci_tester import DirectUpperTester


@pytest.mark.asyncio
async def test_direct_upper_wait_honors_zero_budget_and_rejects_rf_roles():
    ut = DirectUpperTester()
    with pytest.raises(AssertionError, match='within 0 us'):
        await ut.expect(hci.HCI_Command_Complete_Event, within_us=0)
    with pytest.raises(ValueError, match='no Lower Tester'):
        await ut.expect(hci.HCI_Command_Complete_Event, serving=(object(),))
    ut.on_packet(bytes.fromhex('040e0401030c00'))
    assert await ut.expect(hci.HCI_Command_Complete_Event, within_us=0) is not None


@pytest.mark.asyncio
async def test_air_wait_rejects_condition_first_met_after_a_role_crosses_deadline():
    radio = SimpleNamespace(now_us=0)
    tester = AirTester(radio, None)

    async def keep():
        radio.now_us = 60

    async def wait(duration_us):
        radio.now_us += duration_us

    tester.wait = wait
    role = SimpleNamespace(keep_us=5, keep=keep)
    tester.keep(role)

    with pytest.raises(AssertionError, match='within 10 us'):
        await tester.serve(role, until=tester.reached(60), within_us=10)


@pytest.mark.parametrize(('time_us', 'met'), [(5, True), (20, False)])
@pytest.mark.asyncio
async def test_air_wait_judges_an_hci_event_by_its_iut_time(time_us, met):
    """An HCI event counts by the IUT time it bears, not when the tester sees it.

    A role's event carries the tester from 5 to 60 us, past the 10 us budget;
    the IUT sent the event meanwhile.

    Expected:
        - An event sent at 5 us meets the budget; one sent at 20 us does not.
    """
    radio = SimpleNamespace(now_us=0)
    tester = AirTester(radio, StringIO())

    async def keep():
        radio.now_us = time_us
        tester.ut.on_packet(bytes.fromhex('040e0401030c00'), arrival=0, time_us=time_us)
        radio.now_us = 60

    async def wait(duration_us):
        radio.now_us += duration_us

    tester.wait = wait
    role = SimpleNamespace(keep_us=5, keep=keep)
    tester.keep(role)
    expected = tester.ut.expect(
        hci.HCI_Command_Complete_Event, within_us=10, serving=(role,)
    )
    if met:
        assert (await expected).time_us == time_us
    else:
        with pytest.raises(AssertionError, match='within 10 us'):
            await expected
