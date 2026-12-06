# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller scheduling: the work due before and during a PHY request."""

import asyncio
import socket

import pytest

from bscontroller.runtime.event_loop import ControllerEventLoop


class Clock:
    def __init__(self):
        self.now_us = 0
        self.targets = []

    def advance_to_us(self, target_us):
        self.targets.append(target_us)
        self.now_us = target_us
        return target_us


def test_phy_request_drains_nested_callbacks_tasks_and_ready_io():
    """All ready work runs before a PHY request.

    Purpose: Verify ``run_due_before_us`` flushes nested ``call_soon``
    callbacks, created tasks and ready socket I/O (including work those produce)
    before returning, and does so without advancing the clock.

    Steps:
        1. Register a reader that, on ready data, schedules a task which in turn
           schedules a notification callback.
        2. Queue a chain of 8 nested callbacks and send a byte to the socket.
        3. Await ``run_due_before_us``.

    Expected:
        - It returns ``None`` with all nested callbacks run in order, the
          notification scheduled after its task, and no clock advance.
    """
    clock = Clock()
    events = []
    reader, writer = socket.socketpair()
    try:
        with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
            loop = runner.get_loop()

            async def notification():
                events.append('task')
                loop.call_soon(events.append, 'notification')

            def on_read():
                assert reader.recv(1) == b'x'
                loop.remove_reader(reader)
                loop.call_soon(loop.create_task, notification())

            def nested(depth):
                events.append(depth)
                if depth:
                    loop.call_soon(nested, depth - 1)

            async def exercise():
                loop.add_reader(reader, on_read)
                writer.sendall(b'x')
                loop.call_soon(nested, 8)
                assert await loop.run_due_before_us(loop.now_us) is None
                assert [item for item in events if isinstance(item, int)] == list(
                    range(8, -1, -1)
                )
                assert events.index('notification') > events.index('task')
                assert clock.targets == []

            runner.run(exercise())
    finally:
        reader.close()
        writer.close()


def test_phy_request_runs_timer_before_future_radio_start():
    """A timer due before a future radio start runs first, keeping RF time.

    Purpose: Verify ``run_due_before_us(time_us=...)`` lets a timer that is
    due before the requested radio start fire (advancing the clock only to the
    timer), returning no limit and leaving simulation time short of the start.

    Steps:
        1. Schedule a 2 ms timer that records the clock when it fires.
        2. Call ``run_due_before_us`` with a 3000-us start.

    Expected:
        - The timer fired at ~2000 us; the returned limit is ``None`` and the
          clock is still below 3000 us.
    """
    clock = Clock()
    events = []
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()

        async def exercise():
            loop.call_later(0.002, lambda: events.append(clock.now_us))
            limit = await loop.run_due_before_us(time_us=3_000)
            assert events == [pytest.approx(2_000, abs=1)]
            assert limit is None
            assert clock.now_us < 3_000

        runner.run(exercise())


def test_controller_wait_deadline_uses_simulation_timer():
    """A request that starts now returns the next timer's deadline.

    Purpose: Verify ``run_due_before_us`` at the current time returns the
    simulation-time deadline of the earliest pending timer without advancing the
    clock, so the caller can bound its radio wait by that timer.

    Steps:
        1. Schedule a 0.5 ms timer.
        2. Call ``run_due_before_us`` and read the returned limit.

    Expected:
        - The returned limit approximates 500 us and the clock did not advance.
    """
    clock = Clock()
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()

        async def exercise():
            timer = loop.call_later(0.0005, lambda: None)
            try:
                limit = await loop.run_due_before_us(loop.now_us)
                assert limit == pytest.approx(500, abs=1)
                assert clock.targets == []
            finally:
                timer.cancel()

        runner.run(exercise())


def test_controller_rejects_overlapping_requests_and_clears_cancelled_one():
    """Only one PHY request is allowed, and a cancelled one clears it.

    Purpose: Verify ``run_due_before_us`` rejects a second concurrent request,
    and that cancelling the first clears the pending request so a new one
    succeeds.

    Steps:
        1. Start a first ``run_due_before_us`` task and let it register.
        2. Attempt a second request; cancel the first and await its
           cancellation.
        3. Issue a fresh request.

    Expected:
        - The second request raises RuntimeError 'one pending PHY request'.
        - After cancel the pending request is ``None`` and a new request returns
          ``None``.
    """
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(Clock())) as runner:
        loop = runner.get_loop()

        async def exercise():
            first = asyncio.create_task(loop.run_due_before_us(loop.now_us))
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError, match='one pending PHY request'):
                await loop.run_due_before_us(loop.now_us)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert await loop.run_due_before_us(loop.now_us) is None

        runner.run(exercise())


@pytest.mark.parametrize(
    'delay_us,expected_events,expected_limit', [(500, [500], None), (501, [], 501)]
)
def test_phy_request_uses_the_same_rounded_deadline_as_timers(
    delay_us, expected_events, expected_limit
):
    """PHY requests and timers share one rounded deadline comparison.

    Purpose: Verify ``run_due_before_us(time_us=501)`` fires a timer whose
    rounded deadline is at or before the start (running it and returning no
    limit), but returns the start as a limit when the timer is later, using the
    same microsecond rounding as timers.

    Steps:
        1. Schedule a timer at ``delay_us`` microseconds that records the clock.
        2. Call ``run_due_before_us`` with ``start_us=501``.

    Expected:
        - For 500 us the timer runs and the limit is ``None``; for 501 us the
          timer does not run and the returned limit is 501.
    """
    clock = Clock()
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()
        events = []

        async def scenario():
            timer = loop.call_later(
                delay_us / 1_000_000, lambda: events.append(clock.now_us)
            )
            try:
                assert await loop.run_due_before_us(time_us=501) == expected_limit
                assert events == expected_events
            finally:
                timer.cancel()

        runner.run(scenario())


def test_phy_request_runs_a_timer_due_at_the_requested_start():
    """A request at the current time waits for a timer due at that time.

    Purpose: Verify the loop does not admit a request whose limit would be the
    current time, as an abort reevaluation at ``now_us`` asks, while a timer
    is due then; the timer runs first and the limit is the next deadline.
    """
    clock = Clock()
    clock.now_us = 1_000
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()
        events = []

        async def scenario():
            loop.call_at(0.001, events.append, 'due')
            later = loop.call_at(0.002, lambda: None)
            try:
                assert await loop.run_due_before_us(time_us=1_000) == 2_000
                assert events == ['due']
                assert clock.targets == []
            finally:
                later.cancel()

        runner.run(scenario())
