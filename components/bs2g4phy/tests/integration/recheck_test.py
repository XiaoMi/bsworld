# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Abort reevaluation: the PHY pauses a TX or RX at its recheck time.

A request's ``recheck_us`` is its first pause. At each pause the PHY waits
for ``reevaluate(now_us, abort_us)``, which returns the new abort and the
next recheck time.
"""

import asyncio

import pytest
from phy_helpers import (
    ADDRESS,
    FREQUENCY_MHZ,
    IO_TIMEOUT_SECONDS,
    frame_end_us,
    new_sim_id,
    receive,
    run_devices,
    running_phy,
    transmit,
    wait,
)

from bs2g4phy import NEVER, PhySimulation, RxStatus
from bs2g4phy.ble import receive_coded, transmit_coded

FRAME = bytes(range(10))
# 840 us of airtime at 1M: long enough to pause inside its payload.
LONG_FRAME = bytes(range(100))


class Pauses:
    """A reevaluation that records each pause and answers from ``answers``.

    Each answer maps ``(now_us, abort_us)`` to the new ``(abort_us,
    recheck_us)``; the last one repeats.
    """

    def __init__(self, *answers):
        self.answers = list(answers)
        self.seen: list[tuple[int, int]] = []

    async def __call__(self, now_us: int, abort_us: int) -> tuple[int, int]:
        self.seen.append((now_us, abort_us))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return answer(now_us, abort_us)


def keep_every(step_us):
    return lambda now_us, abort_us: (abort_us, now_us + step_us)


def abort_now(now_us, abort_us):
    return now_us, NEVER


def continue_to_the_end(now_us, abort_us):
    return abort_us, NEVER


def test_search_pauses_at_each_recheck_and_still_receives_the_frame(
    tmp_path,
) -> None:
    pauses = Pauses(keep_every(1_000))

    with running_phy(tmp_path) as (tx, rx):
        _, reception = run_devices(
            (tx, transmit(tx, FRAME, start_us=3_500)),
            (
                rx,
                receive(
                    rx, start_us=1, until_us=5_000, recheck_us=1_000, reevaluate=pauses
                ),
            ),
        )

    assert pauses.seen == [(1_000, NEVER), (2_000, NEVER), (3_000, NEVER)]
    assert reception.status == RxStatus.OK and reception.packet == FRAME
    assert reception.last_us == frame_end_us(FRAME, 3_500) - 1


def test_abort_at_a_pause_ends_the_search_there(tmp_path) -> None:
    pauses = Pauses(abort_now)

    async def search_then_wait(rx):
        reception = await receive(
            rx, start_us=1, until_us=5_000, recheck_us=1_000, reevaluate=pauses
        )
        # The device goes on from the abort.
        await rx.wait(2_000, timeout=IO_TIMEOUT_SECONDS)
        return reception

    with running_phy(tmp_path, devices=1) as (rx,):
        (reception,) = run_devices((rx, search_then_wait(rx)))

    assert pauses.seen == [(1_000, NEVER)]
    assert reception.status == RxStatus.NO_SYNC and reception.last_us == 1_000


@pytest.mark.parametrize(
    'answer, status',
    [(continue_to_the_end, RxStatus.OK), (abort_now, RxStatus.CRC_ERROR)],
)
def test_pause_inside_a_frame_continues_or_aborts_it(tmp_path, answer, status) -> None:
    pauses = Pauses(answer)
    simulation = PhySimulation(new_sim_id(), log_dir=tmp_path, crc_error_data=True)
    end_us = frame_end_us(LONG_FRAME, 100)

    with running_phy(tmp_path, simulation) as (tx, rx):
        _, reception = run_devices(
            (tx, transmit(tx, LONG_FRAME, start_us=100)),
            (
                rx,
                receive(
                    rx, start_us=1, until_us=300, recheck_us=500, reevaluate=pauses
                ),
            ),
        )

    assert pauses.seen == [(500, NEVER)]
    assert reception.status == status
    assert reception.size == len(LONG_FRAME)
    assert reception.last_us == (end_us - 1 if status == RxStatus.OK else 500)


def test_transmission_pauses_at_its_rechecks_and_can_be_cut_short(tmp_path) -> None:
    pauses = Pauses(keep_every(200), abort_now)
    simulation = PhySimulation(new_sim_id(), log_dir=tmp_path, crc_error_data=True)

    with running_phy(tmp_path, simulation) as (tx, rx):
        last_tx_us, reception = run_devices(
            (
                tx,
                transmit(
                    tx, LONG_FRAME, start_us=100, recheck_us=300, reevaluate=pauses
                ),
            ),
            (rx, receive(rx, start_us=1, until_us=300)),
        )

    assert pauses.seen == [(300, NEVER), (500, NEVER)]
    assert last_tx_us == 500
    # The receiver locked on the frame, which stopped at 500.
    assert reception.size == len(LONG_FRAME) and not reception.crc_ok


def test_recheck_before_the_frame_moves_to_its_start(tmp_path) -> None:
    pauses = Pauses(continue_to_the_end)

    with running_phy(tmp_path, devices=1) as (tx,):
        # The PHY rejects a recheck before the TX start.
        (last_tx_us,) = run_devices(
            (tx, transmit(tx, FRAME, start_us=400, recheck_us=100, reevaluate=pauses))
        )

    assert pauses.seen == [(400, NEVER)]
    assert last_tx_us == frame_end_us(FRAME, 400) - 1


def test_coded_reception_pauses_inside_its_second_part(tmp_path) -> None:
    # FEC block 1 ends at 476, and the S=8 frame at 476 + (10 * 8 + 3) * 8.
    end_us = 476 + (len(FRAME) * 8 + 3) * 8
    pauses = Pauses(continue_to_the_end)

    async def send(tx):
        async with tx.request(timeout=IO_TIMEOUT_SECONDS):
            await transmit_coded(
                tx,
                FRAME,
                start_us=100,
                fec1_end_us=476,
                end_us=end_us,
                address=ADDRESS,
                frequency_mhz=FREQUENCY_MHZ,
                coding=8,
                power_dbm=0,
                on_time=lambda _: None,
            )

    async def search(rx):
        async with rx.request(
            timeout=IO_TIMEOUT_SECONDS, recheck_us=800, reevaluate=pauses
        ):
            return await receive_coded(
                rx,
                start_us=1,
                until_us=600,
                deadline_us=NEVER,
                address=ADDRESS,
                frequency_mhz=FREQUENCY_MHZ,
                sync_us=336,
                header_us=16,
                packet_size=(1, 255),
                on_time=lambda _: None,
            )

    with running_phy(tmp_path) as (tx, rx):
        _, (reception, coding) = run_devices((tx, send(tx)), (rx, search(rx)))

    assert pauses.seen == [(800, NEVER)]
    assert coding == 8
    assert reception.status == RxStatus.OK and reception.packet == FRAME
    assert reception.last_us == end_us - 1


def test_coded_transmission_aborted_in_its_first_part_ends_there(tmp_path) -> None:
    # FEC block 1 runs from 100 to 476; the pause at 200 aborts it.
    end_us = 476 + (len(FRAME) * 8 + 3) * 8
    pauses = Pauses(abort_now)
    ends = []

    async def send(tx):
        async with tx.request(
            timeout=IO_TIMEOUT_SECONDS, recheck_us=200, reevaluate=pauses
        ):
            await transmit_coded(
                tx,
                FRAME,
                start_us=100,
                fec1_end_us=476,
                end_us=end_us,
                address=ADDRESS,
                frequency_mhz=FREQUENCY_MHZ,
                coding=8,
                power_dbm=0,
                on_time=ends.append,
            )

    async def search(rx):
        async with rx.request(timeout=IO_TIMEOUT_SECONDS):
            return await receive_coded(
                rx,
                start_us=1,
                until_us=600,
                deadline_us=NEVER,
                address=ADDRESS,
                frequency_mhz=FREQUENCY_MHZ,
                sync_us=336,
                header_us=16,
                packet_size=(1, 255),
                on_time=lambda _: None,
            )

    with running_phy(tmp_path) as (tx, rx):
        _, reception = run_devices((tx, send(tx)), (rx, search(rx)))

    assert pauses.seen == [(200, NEVER)]
    # The first part stopped at the abort, and the second part never started.
    assert ends == [200]
    assert reception is None


@pytest.mark.parametrize(
    'failure',
    [RuntimeError('the Host failed'), asyncio.CancelledError()],
    ids=['error', 'cancelled'],
)
def test_failed_reevaluation_answers_the_phy_before_disconnecting(
    tmp_path, failure
) -> None:
    async def fail(now_us, abort_us):
        raise failure

    async def search(rx):
        with pytest.raises(type(failure)):
            await receive(
                rx, start_us=1, until_us=5_000, recheck_us=1_000, reevaluate=fail
            )
        return rx.read_fd

    with running_phy(tmp_path) as (other, rx):
        granted_us, read_fd = run_devices((other, wait(other, 3_000)), (rx, search(rx)))

    # The failed device disconnected; the PHY went on and exits cleanly.
    assert read_fd is None
    assert granted_us == 3_000


@pytest.mark.parametrize(
    'answer',
    [
        lambda now_us, abort_us: (abort_us, now_us),
        lambda now_us, abort_us: (now_us - 1, NEVER),
        lambda now_us, abort_us: (NEVER + 1, NEVER),
        lambda now_us, abort_us: (float(now_us + 1), NEVER),
    ],
    ids=['recheck-now', 'abort-past', 'abort-overflow', 'fractional-abort'],
)
def test_invalid_reevaluation_fails_without_stopping_the_phy(tmp_path, answer) -> None:
    async def search(rx):
        with pytest.raises(ValueError, match='must follow 1000'):
            await receive(
                rx,
                start_us=1,
                until_us=5_000,
                recheck_us=1_000,
                reevaluate=Pauses(answer),
            )

    with running_phy(tmp_path) as (other, rx):
        granted_us, _ = run_devices((other, wait(other, 3_000)), (rx, search(rx)))

    assert granted_us == 3_000
