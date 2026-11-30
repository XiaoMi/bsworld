# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller scheduling, ready-work draining and PHY admission gates."""

import asyncio
import socket
import time

import pytest

from bscontroller.runtime.event_loop import ControllerEventLoop

requires_runner = pytest.mark.skipif(
    not hasattr(asyncio, 'Runner'), reason='asyncio.Runner requires Python 3.11'
)


class Clock:
    def __init__(self):
        self.now_us = 0
        self.targets = []

    def advance_to_us(self, target_us):
        self.targets.append(target_us)
        self.now_us = target_us
        return target_us


@requires_runner
def test_controller_gate_drains_nested_callbacks_tasks_and_ready_io():
    """The controller gate drains all ready work before a PHY request.

    Purpose: Verify ``before_phy_request`` flushes nested ``call_soon``
    callbacks, created tasks and ready socket I/O (including work those produce)
    before returning, and does so without advancing the clock.

    Steps:
        1. Register a reader that, on ready data, schedules a task which in turn
           schedules a notification callback.
        2. Queue a chain of 8 nested callbacks and send a byte to the socket.
        3. Await ``before_phy_request``.

    Expected:
        - It returns ``None`` with all nested callbacks run in order, the
          notification scheduled after its task, and no clock advance.
    """
    clock = Clock()
    events = []
    reader, writer = socket.socketpair()
    try:
        with asyncio.Runner(loop_factory=ControllerEventLoop) as runner:
            loop = runner.get_loop()
            loop.bind_clock(clock)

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
                assert await loop.before_phy_request() is None
                assert [item for item in events if isinstance(item, int)] == list(
                    range(8, -1, -1)
                )
                assert events.index('notification') > events.index('task')
                assert clock.targets == []
                loop.unbind_clock()

            runner.run(exercise())
    finally:
        reader.close()
        writer.close()


@requires_runner
def test_controller_gate_services_timer_before_future_radio_start():
    """The gate runs a timer due before a future radio start, keeping RF time.

    Purpose: Verify ``before_phy_request(start_us=...)`` lets a timer that is
    due before the requested radio start fire (advancing the clock only to the
    timer), returning no limit and leaving simulation time short of the start.

    Steps:
        1. Schedule a 2 ms timer that records the clock when it fires.
        2. Call ``before_phy_request`` with a 3000-us start.

    Expected:
        - The timer fired at ~2000 us; the returned limit is ``None`` and the
          clock is still below 3000 us.
    """
    clock = Clock()
    events = []
    with asyncio.Runner(loop_factory=ControllerEventLoop) as runner:
        loop = runner.get_loop()
        loop.bind_clock(clock)

        async def exercise():
            loop.call_later(0.002, lambda: events.append(clock.now_us))
            limit = await loop.before_phy_request(start_us=3_000)
            assert events == [pytest.approx(2_000, abs=1)]
            assert limit is None
            assert clock.now_us < 3_000
            loop.unbind_clock()

        runner.run(exercise())


@requires_runner
def test_controller_wait_deadline_uses_simulation_timer():
    """With no radio start the gate returns the next timer's deadline.

    Purpose: Verify ``before_phy_request`` with no ``start_us`` returns the
    simulation-time deadline of the earliest pending timer without advancing the
    clock, so the caller can bound its radio wait by that timer.

    Steps:
        1. Schedule a 0.5 ms timer.
        2. Call ``before_phy_request`` and read the returned limit.

    Expected:
        - The returned limit approximates 500 us and the clock did not advance.
    """
    clock = Clock()
    with asyncio.Runner(loop_factory=ControllerEventLoop) as runner:
        loop = runner.get_loop()
        loop.bind_clock(clock)

        async def exercise():
            timer = loop.call_later(0.0005, lambda: None)
            try:
                limit = await loop.before_phy_request()
                assert limit == pytest.approx(500, abs=1)
                assert clock.targets == []
            finally:
                timer.cancel()
                loop.unbind_clock()

        runner.run(exercise())


@requires_runner
def test_controller_rejects_overlapping_requests_and_clears_cancelled_gate():
    """Only one PHY request is allowed, and a cancelled one clears the gate.

    Purpose: Verify ``before_phy_request`` rejects a second concurrent request,
    that cancelling the first clears the pending gate so a new request
    succeeds, and that ``interrupt`` cancels a pending request.

    Steps:
        1. Start a first ``before_phy_request`` task and let it register.
        2. Attempt a second request; cancel the first and await its
           cancellation.
        3. Issue a fresh request, then call ``interrupt`` and await another.

    Expected:
        - The second request raises RuntimeError 'one pending PHY request'.
        - After cancel the pending gate is ``None`` and a new request returns
          ``None``; after ``interrupt`` the next request raises CancelledError.
    """
    with asyncio.Runner(loop_factory=ControllerEventLoop) as runner:
        loop = runner.get_loop()

        async def exercise():
            first = asyncio.create_task(loop.before_phy_request())
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError, match='one pending PHY request'):
                await loop.before_phy_request()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert await loop.before_phy_request() is None
            loop.interrupt()
            with pytest.raises(asyncio.CancelledError):
                await loop.before_phy_request()

        runner.run(exercise())


@requires_runner
def test_controller_phy_io_watchdog_and_closed_loop_interrupt():
    """The PHY I/O wait times out on its deadline and a closed loop interrupts.

    Purpose: Verify ``wait_for_phy_io`` raises a descriptive TimeoutError when
    its deadline has already passed with no I/O, and that ``interrupt`` is safe
    to call after the loop is closed.

    Steps:
        1. Call ``wait_for_phy_io`` for a readable socket with a deadline in the
           past.
        2. After the runner exits (loop closed), call ``interrupt``.

    Expected:
        - ``wait_for_phy_io`` raises TimeoutError mentioning 'waiting for
          BabbleSim'.
        - ``interrupt`` on the closed loop does not raise.
    """
    reader, writer = socket.socketpair()
    try:
        with asyncio.Runner(loop_factory=ControllerEventLoop) as runner:
            loop = runner.get_loop()
            with pytest.raises(TimeoutError, match='waiting for BabbleSim'):
                loop.wait_for_phy_io(
                    reader.fileno(), write=False, deadline=time.monotonic()
                )
        loop.interrupt()
    finally:
        reader.close()
        writer.close()


@requires_runner
@pytest.mark.parametrize(
    'delay_us,expected_events,expected_limit', [(500, [500], None), (501, [], 501)]
)
def test_controller_gate_uses_the_same_rounded_deadline_as_timers(
    delay_us, expected_events, expected_limit
):
    """The PHY gate and timers share one rounded deadline comparison.

    Purpose: Verify ``before_phy_request(start_us=501)`` fires a timer whose
    rounded deadline is at or before the start (running it and returning no
    limit), but returns the start as a limit when the timer is later, using the
    same microsecond rounding as timers.

    Steps:
        1. Schedule a timer at ``delay_us`` microseconds that records the clock.
        2. Call ``before_phy_request`` with ``start_us=501``.

    Expected:
        - For 500 us the timer runs and the limit is ``None``; for 501 us the
          timer does not run and the returned limit is 501.
    """
    clock = Clock()
    with asyncio.Runner(loop_factory=ControllerEventLoop) as runner:
        loop = runner.get_loop()
        loop.bind_clock(clock)
        events = []

        async def scenario():
            timer = loop.call_later(
                delay_us / 1_000_000, lambda: events.append(clock.now_us)
            )
            try:
                assert await loop.before_phy_request(start_us=501) == expected_limit
                assert events == expected_events
            finally:
                timer.cancel()
                loop.unbind_clock()

        runner.run(scenario())
