# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""How scanning and initiating share the primary-channel receiver.

``ScanningManager.take_slice`` ends each slice at the first window boundary
of either role and gives it to a role in its window. When both roles are in
their windows they alternate, one turn per slice taken. These tables walk the
slices the Link Layer would run, without radio traffic.
"""

import pytest

from bscontroller.address import Address
from bscontroller.linklayer.discovery import Initiating, Scanning
from bscontroller.linklayer.link import RadioLink
from bscontroller.radio.base import Phy
from tests.unit.helpers import PARAMETERS
from tests.unit.linklayer.air.advertising import (
    configure_extended,
    enable_extended,
    enable_legacy,
    scan_legacy,
)
from tests.unit.linklayer.air.extended_scanning_test import (
    auxiliary,
    primary,
    scan,
)
from tests.unit.linklayer.air.harness import (
    PEER,
    AirHarness,
    PduType,
    adv_nonconn_ind,
    adv_scan_ind,
    hci,
)
from tests.unit.linklayer.air.lifetime_test import Recorder

SELF = Address('F0:F1:F2:F3:F4:01')


@pytest.fixture
def link():
    harness = AirHarness()
    yield RadioLink(harness.radio, Recorder())
    harness.close()


def slices(link, until_us):
    """The (start, end, role) slices up to ``until_us``; role is None if idle."""
    scanning = link.roles.scanning
    taken = []
    while link.radio.now_us < until_us:
        event = scanning.take_slice(until_us)
        role = (
            None
            if event.channel is None
            else 'initiate'
            if event.initiator is not None
            else 'scan'
        )
        taken.append((link.radio.now_us, event.end_us, role))
        link.radio.now_us = event.end_us
    return taken


def start(link, scan=None, initiate=None):
    """Start the roles; each is ``(interval_us, window_us, start_us)``."""
    scanning = link.roles.scanning
    if scan is not None:
        interval, window, start_us = scan
        scanning.start(Scanning(SELF, interval, window), SELF, 0, 0)
        scanning.active.start_us = start_us
    if initiate is not None:
        interval, window, start_us = initiate
        scanning.start_initiating(
            Initiating(SELF, PEER, interval, window, PARAMETERS, start_us)
        )


@pytest.mark.parametrize(
    ('scan', 'initiate', 'expected'),
    [
        pytest.param(
            (60_000, 30_000, 0),
            (60_000, 5_000, 10_000),
            [
                (0, 10_000, 'scan'),
                (10_000, 15_000, 'initiate'),
                (15_000, 30_000, 'scan'),
                (30_000, 60_000, None),
                (60_000, 70_000, 'scan'),
                (70_000, 75_000, 'scan'),
                (75_000, 90_000, 'scan'),
                (90_000, 120_000, None),
            ],
            id='initiating-inside-scan-windows',
        ),
        pytest.param(
            (10_000, 10_000, 0),
            (10_000, 10_000, 0),
            [
                (0, 10_000, 'initiate'),
                (10_000, 20_000, 'scan'),
                (20_000, 30_000, 'initiate'),
                (30_000, 40_000, 'scan'),
            ],
            id='both-scanning-continuously',
        ),
        pytest.param(
            (60_000, 30_000, 0),
            (60_000, 30_000, 30_000),
            [
                (0, 30_000, 'scan'),
                (30_000, 60_000, 'initiate'),
                (60_000, 90_000, 'scan'),
                (90_000, 120_000, 'initiate'),
            ],
            id='windows-that-abut',
        ),
        pytest.param(
            None,
            (60_000, 5_000, 10_000),
            [
                (0, 10_000, None),
                (10_000, 15_000, 'initiate'),
                (15_000, 70_000, None),
                (70_000, 75_000, 'initiate'),
            ],
            id='initiating-alone',
        ),
    ],
)
def test_slices_end_at_the_first_boundary_of_either_role(
    link, scan, initiate, expected
):
    """Neither role's window is covered by the other's slice.

    Expected:
        - Each slice ends at the earliest boundary of either role.
        - A role alone in its window gets the slice; two in their windows
          alternate, one turn per slice taken.
    """
    start(link, scan, initiate)
    until_us = expected[-1][1]
    assert slices(link, until_us) == expected


def test_scan_duration_ends_inside_an_initiating_slice(link):
    """A scan duration that ends while initiating holds the receiver still
    times out on time (Vol 4, Part E, 7.8.65).

    Expected:
        - The initiating slice ends at the duration; the timeout is reported
          then, and initiating keeps the receiver afterwards.
    """
    scanning = link.roles.scanning
    scanning.start(Scanning(SELF, 60_000, 60_000), SELF, 10_000, 0)
    scanning.start_initiating(Initiating(SELF, PEER, 60_000, 60_000, PARAMETERS, 0))
    assert slices(link, 60_000) == [
        (0, 10_000, 'initiate'),
        (10_000, 60_000, 'initiate'),
    ]
    assert scanning.active is None
    assert link.listener.events == [('on_scan_timeout', ())]


@pytest.mark.parametrize('enable', [True, False])
def test_scan_search_replans_for_new_advertising(iut, enable):
    """Enabling advertising replans the scan; a read-only command leaves it alone."""
    scan_legacy(iut, interval=1600, window=1600)
    end_us = 1_000_000
    pause_us = 100_000
    with iut.pause_radio(iut.link.advance_to_us(end_us), 'receive'):
        iut.radio.now_us = pause_us
        if enable:
            enable_legacy(iut)
        else:
            iut.ut(hci.HCI_Read_BD_ADDR_Command())
    assert iut.link.scan is not None
    if enable:
        assert iut.lt_rx(PduType.ADV_IND).start_us == pause_us + 1
    else:
        assert iut.radio.listens == [(pause_us + 1, end_us, 37, Phy.LE_1M)]
        iut.lt_rx_q_is_empty()


def with_new_work(iut, monkeypatch):
    """Wake times that a test adds stand for work planned during a scan."""
    planned = set()
    wake_times = iut.link.wake_times
    monkeypatch.setattr(iut.link, 'wake_times', lambda: wake_times() | planned)
    return planned


@pytest.mark.parametrize(
    ('search_end_us', 'due_us', 'delivered'),
    [(1000, 250, False), (245, 250, False), (245, 2000, True)],
)
def test_only_competing_radio_work_shortens_scan_reception(
    iut, monkeypatch, search_end_us, due_us, delivered
):
    """New work can cut short a frame acquired in the search window."""
    planned = with_new_work(iut, monkeypatch)
    scan_legacy(iut)
    iut.lt_tx(adv_nonconn_ind(), channel=37, at=200)

    with iut.pause_radio(iut.link.advance_to_us(search_end_us), 'receive'):
        iut.radio.now_us = 100
        planned.add(due_us - 1)

    assert iut.radio.listens[0][1] == min(due_us - 1, search_end_us)
    assert bool(iut.radio.delivered) == delivered


def test_new_radio_claim_keeps_the_report_but_prevents_a_scan_request(iut, monkeypatch):
    planned = with_new_work(iut, monkeypatch)
    scan_legacy(iut, active=True)
    iut.lt_tx(adv_scan_ind(), channel=37, at=200)

    with iut.pause_radio(iut.link.advance_to_us(1000), 'receive'):
        iut.radio.now_us = 100
        planned.add(349)

    iut.ut_rx_report(address=PEER)
    iut.lt_rx_q_is_empty()


def test_new_advertising_replans_a_scan_awaiting_its_auxiliary_pdu(iut):
    """A scanner waiting for an AuxPtr target yields to new advertising.

    The AuxPtr points 160 ms ahead; the Host enables extended advertising
    while the scanner waits for it.

    Expected:
        - The first ADV_EXT_IND goes out just after the enable, not after
          the auxiliary reception it would otherwise wait for.
    """
    scan(iut)
    configure_extended(iut, primary_advertising_channel_map=1)
    iut.lt_tx(primary(offset=160_020), channel=37, at=20_000)
    iut.lt_tx(auxiliary(), channel=12, at=180_020)
    pause_us = 100_000
    with iut.pause_radio(iut.link.advance_to_us(400_000), 'receive', occurrence=2):
        iut.radio.now_us = pause_us
        enable_extended(iut)
    sent = iut.lt_rx_all()
    assert sent and sent[0].kind == PduType.ADV_EXT_IND
    assert sent[0].start_us < pause_us + 1_000
