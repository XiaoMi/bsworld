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


def test_phy_request_drains_ready_work_and_idle_waiters():
    """Timers, socket I/O and nested callbacks run before idle waiters.

    ``run_due_now`` returns after both live idle waiters and the work they
    schedule. A cancelled waiter is skipped and the clock does not advance.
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

            def first_idle(_):
                events.append(('first idle', loop.next_work_us()))
                loop.call_soon(loop.call_soon, events.append, 'first idle callback')

            def second_idle(_):
                events.append(('second idle', loop.next_work_us()))
                loop.call_soon(events.append, 'second idle callback')

            async def exercise():
                loop.add_reader(reader, on_read)
                writer.sendall(b'x')
                loop.call_soon(nested, 8)
                loop.call_at_us(clock.now_us, events.append, 'due timer')
                loop.when_idle().add_done_callback(first_idle)
                cancelled = loop.when_idle()
                loop.when_idle().add_done_callback(second_idle)
                cancelled.cancel()
                assert await loop.run_due_now(100) is None
                assert cancelled.cancelled()
                assert [item for item in events if isinstance(item, int)] == list(
                    range(8, -1, -1)
                )
                assert events.index('notification') > events.index('task')
                assert events.index('due timer') < events.index(('first idle', 0))
                assert events.index('notification') < events.index(('first idle', 0))
                assert events[-4:] == [
                    ('first idle', 0),
                    'first idle callback',
                    ('second idle', 100),
                    'second idle callback',
                ]
                assert clock.targets == []

            runner.run(exercise())
    finally:
        reader.close()
        writer.close()


@pytest.mark.parametrize('delay_us', [500, 172_800_000_000])
def test_controller_wait_deadline_uses_simulation_timer(delay_us):
    """The PHY sees the next timer's deadline even beyond the selector's wait cap."""
    clock = Clock()
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()

        async def exercise():
            timer = loop.call_later(delay_us / 1_000_000, lambda: None)
            try:
                limit = await loop.run_due_now()
                assert limit == pytest.approx(delay_us, abs=1)
                assert clock.targets == []
            finally:
                timer.cancel()

        runner.run(exercise())


def test_controller_rejects_overlapping_requests_and_clears_cancelled_one():
    """Only one PHY request is allowed, and a cancelled one clears it.

    Purpose: Verify ``run_due_now`` rejects a second concurrent request,
    and that cancelling the first clears the pending request so a new one
    succeeds.

    Steps:
        1. Start a first ``run_due_now`` task and let it register.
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
            first = asyncio.create_task(loop.run_due_now())
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError, match='one pending PHY request'):
                await loop.run_due_now()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert await loop.run_due_now() is None

        runner.run(exercise())


@pytest.mark.parametrize(
    'delay_us,expected_events,expected_limit', [(500, [500], None), (501, [], 501)]
)
def test_work_due_now_uses_the_same_rounded_deadline_as_timers(
    delay_us, expected_events, expected_limit
):
    """The work due now and timers share one rounded deadline comparison.

    Purpose: Verify ``run_due_now`` at 500 us fires a timer whose rounded
    deadline is now (running it and returning no limit), but returns a later
    timer's deadline as the limit, using the same microsecond rounding as
    timers.

    Steps:
        1. At 500 us, schedule a timer at ``delay_us`` that records the clock.
        2. Call ``run_due_now``.

    Expected:
        - For 500 us the timer runs and the limit is ``None``; for 501 us the
          timer does not run and the returned limit is 501.
    """
    clock = Clock()
    clock.now_us = 500
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()
        events = []

        async def scenario():
            timer = loop.call_at(
                delay_us / 1_000_000, lambda: events.append(clock.now_us)
            )
            try:
                assert await loop.run_due_now() == expected_limit
                assert events == expected_events
                assert clock.targets == []
            finally:
                timer.cancel()

        runner.run(scenario())


def test_work_due_now_includes_a_timer_due_now():
    """The work due now includes a timer due at the current time.

    Purpose: Verify the loop does not return a limit that would be the
    current time, as an abort reevaluation at a pause would see, while a timer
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
                assert await loop.run_due_now() == 2_000
                assert events == ['due']
                assert clock.targets == []
            finally:
                later.cancel()

        runner.run(scenario())


def test_next_work_is_the_idle_waiter_timer_or_radio_plan():
    """Live idle waiters run now, before the next timer or Link Layer action."""
    clock = Clock()
    clock.now_us = 1_000
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()

        async def scenario():
            assert loop.next_work_us() == 1_000
            timer = loop.call_at(0.003, lambda: None)
            assert await loop.run_due_now(5_000) == 3_000
            assert loop.next_work_us() == 3_000
            timer.cancel()
            assert loop.next_work_us() == 5_000
            assert await loop.run_due_now() is None
            assert loop.next_work_us() == 5_000
            idle = loop.when_idle()
            assert loop.next_work_us() == 1_000
            idle.cancel()
            assert loop.next_work_us() == 5_000

        runner.run(scenario())


def test_controller_honors_integer_timer_deadlines_and_shutdown():
    clock = Clock()
    clock.now_us = (2**33 * 1_000_000) + 6
    start_us = clock.now_us
    with asyncio.Runner(loop_factory=lambda: ControllerEventLoop(clock)) as runner:
        loop = runner.get_loop()
        fired = []

        async def scenario():
            loop.call_at_us(start_us, lambda: fired.append(loop.now_us))
            loop.call_at_us(start_us + 1, lambda: fired.append(loop.now_us))
            float_timer = loop.call_later(10e-6, pytest.fail, 'float timer fired')
            assert await loop.run_due_now(start_us + 100) == start_us + 1
            assert fired == [start_us]
            assert loop.next_work_us() == start_us + 1
            assert clock.targets == []
            float_timer.cancel()

            loop.finish()
            await loop.sleep_until_us(start_us + 2)
            assert fired == [start_us, start_us + 1]
            assert loop.now_us == start_us + 2
            assert clock.targets == []

        runner.run(scenario())
