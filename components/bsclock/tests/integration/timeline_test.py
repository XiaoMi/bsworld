# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Asyncio loops on BabbleSim clocks share the PHY's timeline."""

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from bs2g4phy import PhySimulation

from bsclock import DEFAULT_MAX_IDLE_STEP_US, AsyncioSimulationEventLoop, BabbleSimClock

IO_TIMEOUT_SECONDS = 10.0


def new_simulation(tmp_path):
    return PhySimulation(f'bsclock_{uuid.uuid4().hex[:12]}', log_dir=tmp_path)


def run_on_clock(clock, main):
    """Take the first grant, run ``main()`` on the clock, then leave the PHY."""
    try:
        clock.synchronize()
        loop_factory = partial(
            AsyncioSimulationEventLoop, clock, DEFAULT_MAX_IDLE_STEP_US
        )
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(main())
    finally:
        clock.close()


def run_clocks(simulation, *mains):
    """Run each ``main()`` on its own clock, loop and thread; return the results.

    Every clock takes its first grant in its own thread: the PHY grants time
    only once every participant has a request pending.
    """
    clocks = [
        BabbleSimClock(simulation.add_device(), IO_TIMEOUT_SECONDS) for _ in mains
    ]
    with simulation:
        try:
            for clock in clocks:
                clock.connect()
            simulation.synchronize()
        except BaseException:
            for clock in clocks:
                clock.close()
            raise
        with ThreadPoolExecutor(len(mains)) as pool:
            futures = [
                pool.submit(run_on_clock, clock, partial(main, clock))
                for clock, main in zip(clocks, mains, strict=True)
            ]
        return [future.result() for future in futures]


def test_integer_timer_runs_at_phy_grant_alongside_asyncio(tmp_path) -> None:
    async def main(clock):
        loop = asyncio.get_running_loop()
        times = []

        def record_timer():
            times.append(('timer', clock.now_us))

        loop.call_at_us(700, record_timer)
        await asyncio.sleep(0.0025)
        times.append(('sleep', clock.now_us))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), 0.003)
        times.append(('timeout', clock.now_us))
        assert loop.time() == clock.now_us / 1_000_000
        return times

    (times,) = run_clocks(new_simulation(tmp_path), main)

    (timer, slept, timed_out) = times
    assert timer == ('timer', 700)
    assert slept == ('sleep', pytest.approx(2_500, abs=1))
    assert timed_out == ('timeout', pytest.approx(slept[1] + 3_000, abs=1))


@pytest.mark.parametrize(
    'sender, received_us',
    [(0, 3_000), (1, 4_000)],
    ids=['sender-first', 'receiver-first'],
)
def test_message_between_loops_arrives_at_a_fixed_time(
    tmp_path, sender, received_us
) -> None:
    """A message between loops on two clocks waits at most one idle step.

    At the same microsecond the PHY grants devices in ID order, and a device
    gets its next grant only after its next request. So a message the first
    device sends at 3000 us reaches the second at 3000 us; one the second
    sends then reaches the first at its next step, 4000 us.
    """
    receiver = []
    arrived = []

    async def send(clock):
        await asyncio.sleep(0.003)
        # The receiver's loop started at 0, before the PHY could grant 3000 us.
        (loop,) = receiver
        loop.call_soon_threadsafe(lambda: arrived.append(loop.clock.now_us))

    async def receive(clock):
        receiver.append(asyncio.get_running_loop())
        await asyncio.sleep(0.010)

    mains = (send, receive) if sender == 0 else (receive, send)
    run_clocks(new_simulation(tmp_path), *mains)

    assert arrived == [received_us]


def test_phy_failure_ends_the_loop_with_an_error(tmp_path) -> None:
    """A PHY that exits becomes a Python error in the loop, not a hang."""
    simulation = new_simulation(tmp_path)
    clock = BabbleSimClock(simulation.add_device(), IO_TIMEOUT_SECONDS)
    other = simulation.add_device().connection()

    async def main(clock):
        await asyncio.sleep(0.010)

    def wait_back_in_time():
        # A request in the past makes the PHY exit with an error.
        other.wait_sync(1_000, IO_TIMEOUT_SECONDS)
        other.wait_sync(500, IO_TIMEOUT_SECONDS)

    with pytest.raises(RuntimeError, match='PHY disconnected'):
        with simulation:
            clock.connect()
            other.connect()
            simulation.synchronize()
            with ThreadPoolExecutor(1) as pool:
                failing = pool.submit(wait_back_in_time)
                try:
                    run_on_clock(clock, partial(main, clock))
                finally:
                    # The PHY's exit also ends the other device's wait. Let
                    # that wait finish before its descriptors close: a close
                    # during its read would fail it with EBADF instead.
                    try:
                        with pytest.raises(RuntimeError, match='PHY disconnected'):
                            failing.result(timeout=IO_TIMEOUT_SECONDS)
                    finally:
                        other.close()

    assert 'has already passed' in (tmp_path / 'phy.log').read_text()
