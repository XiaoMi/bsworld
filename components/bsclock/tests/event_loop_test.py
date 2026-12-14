# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Asyncio timing and dispatch on an external simulation clock."""

import asyncio
import functools
import select
import selectors
import socket
from math import inf, nextafter
from threading import Event, Thread
from unittest.mock import Mock

import pytest

from bsclock import MICROSECONDS_PER_SECOND, SimulationEventLoop
from bsclock.event_loop import _SimulationSelector


class Clock:
    def __init__(self):
        self.now_us = 0
        self.targets = []

    def advance_to_us(self, target_us):
        self.targets.append(target_us)
        self.now_us = target_us
        return target_us


def test_event_loop_sleep_timeout_and_socket_use_standard_asyncio():
    """Standard asyncio sleep, timeout and socket I/O run on simulation time.

    Purpose: Verify that on a simulation loop, ``asyncio.sleep`` advances in
    bounded microsecond steps, ``wait_for`` times out on simulation time, and
    socket reads of ready data do not advance the clock.

    Steps:
        1. Create the loop on a clock; check ``clock`` and ``time()``.
        2. Sleep 25 ms and verify the step schedule and total.
        3. Time out a never-set event after 5 ms.
        4. Read ready bytes from a socket pair and confirm no clock advance.

    Expected:
        - ``time()`` reads the clock from the start; sleep advances in
          <=1000-us steps to 0.025 s; ``wait_for`` raises TimeoutError; the
          socket read returns the data with the clock unchanged.
    """
    clock = Clock()
    with asyncio.Runner(
        loop_factory=functools.partial(SimulationEventLoop, clock)
    ) as runner:
        loop = runner.get_loop()
        assert loop.clock is clock
        assert loop.time() == 0

        async def exercise():
            start = loop.time()
            await asyncio.sleep(0.025)
            assert loop.time() - start == pytest.approx(0.025, abs=0.000002)
            assert clock.targets[:2] == [1_000, 2_000]
            assert all(
                after - before <= 1_000
                for before, after in zip([0, *clock.targets], clock.targets)
            )
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.Event().wait(), 0.005)
            reader, writer = socket.socketpair()
            try:
                reader.setblocking(False)
                writer.sendall(b'packet')
                now = clock.now_us
                assert await loop.sock_recv(reader, 6) == b'packet'
                assert clock.now_us == now
            finally:
                reader.close()
                writer.close()

        runner.run(exercise())


def test_subclass_idle_can_run_work_before_the_next_timer():
    """A subclass that overrides ``idle`` decides how idle time passes.

    Purpose: Verify the loop calls ``idle`` with the time to the next timer
    when nothing is ready, and that an override may schedule work at the
    current time instead of advancing the clock.

    Expected:
        - The first idle call sees the 500-us timer and runs work at time 0.
        - The default ``idle`` then advances the clock to the timer.
    """
    clock = Clock()
    observed = []

    class Loop(SimulationEventLoop):
        def idle(self, timeout):
            if not observed:
                self.call_soon(observed.append, (clock.now_us, round(timeout * 1e6)))
                return
            super().idle(timeout)

    async def exercise():
        await asyncio.sleep(0.0005)

    with asyncio.Runner(loop_factory=lambda: Loop(clock)) as runner:
        runner.run(exercise())
    assert observed == [(0, 500)]
    assert clock.now_us == 500


def test_io_fileno_is_readable_while_the_loop_has_io_ready():
    """A subclass can select the loop's I/O together with its own descriptor.

    Purpose: Verify that ``io_fileno()`` is readable exactly while a
    descriptor the loop watches is ready, and that handling the I/O clears it.

    Expected:
        - Not readable before the peer writes; readable after; clear again
          once the reader has consumed the byte.
    """
    reader, writer = socket.socketpair()
    try:
        with asyncio.Runner(
            loop_factory=functools.partial(SimulationEventLoop, Clock())
        ) as runner:
            loop = runner.get_loop()

            def readable():
                return bool(select.select([loop.io_fileno()], [], [], 0)[0])

            async def exercise():
                received = loop.create_future()
                loop.add_reader(reader, lambda: received.set_result(reader.recv(1)))
                assert not readable()
                writer.sendall(b'x')
                assert readable()
                assert await received == b'x'
                loop.remove_reader(reader)
                assert not readable()

            runner.run(exercise())
    finally:
        reader.close()
        writer.close()


def test_time_and_timers_follow_now_us_which_a_subclass_may_override():
    """A subclass's ``now_us`` is the loop's time, ahead of its clock.

    Purpose: Verify that ``time()`` reads ``now_us`` and that timers become due
    on it, so a subclass can run work at a time its clock has not reached.

    Expected:
        - ``now_us`` is the clock's time by default.
        - With 1.5 ms added, a 1 ms timer runs at once and the clock stays at 0.
    """
    clock = Clock()

    class Loop(SimulationEventLoop):
        ahead_us = 0

        @property
        def now_us(self):
            return self.clock.now_us + self.ahead_us

    fired = []
    with asyncio.Runner(loop_factory=lambda: Loop(clock)) as runner:
        loop = runner.get_loop()
        assert loop.now_us == 0 and loop.time() == 0
        loop.ahead_us = 1_500
        assert loop.time() == 0.0015

        async def exercise():
            loop.call_at(0.001, lambda: fired.append(loop.now_us))
            await asyncio.sleep(0)

        runner.run(exercise())
    assert fired == [1_500]
    assert clock.targets == []


@pytest.mark.parametrize(
    'timeout,step_us',
    [
        (None, 1000),
        (0.002, 1000),
        (nextafter(1e-6, inf), 1),
        (0.000002, 2),
        (0.4e-6, 0),
    ],
)
def test_idle_advances_bounded_simulation_time(timeout, step_us):
    """An idle loop advances simulation time by the bounded step.

    Purpose: Verify ``idle_step_us`` is the max step cut at a shorter timeout
    rounded to whole microseconds, and that the default ``idle`` advances the
    clock by it, so idle waits move simulation time deterministically.

    Expected:
        - ``idle_step_us`` is the full step for None/large, the rounded
          microseconds otherwise, and 0 for a timer due now.
        - The clock advanced once by that step, or not at all for 0.
    """
    clock = Clock()
    loop = SimulationEventLoop(clock, 1000)
    try:
        assert loop.idle_step_us(timeout) == step_us
        loop.idle(timeout)
    finally:
        loop.close()
    assert clock.targets == ([step_us] if step_us else [])


def test_uses_simulation_time_is_a_read_only_marker():
    """The loop marks itself for libraries that do not import bsclock.

    Purpose: Verify ``uses_simulation_time`` is True and read-only on a
    simulation loop, and that a ``getattr`` probe is False on a plain loop.
    """
    loop = SimulationEventLoop(Clock())
    plain = asyncio.new_event_loop()
    try:
        assert loop.uses_simulation_time is True
        with pytest.raises(AttributeError):
            loop.uses_simulation_time = False
        assert getattr(plain, 'uses_simulation_time', False) is False
    finally:
        plain.close()
        loop.close()


def test_selector_hands_idle_time_to_the_loop_only_when_nothing_is_ready():
    """Ready I/O and non-blocking polls never let time pass.

    Purpose: Verify the selector calls the loop's idle hook only when no I/O
    is ready and the poll may block, and then polls again, so I/O that became
    ready meanwhile is returned at once.

    Steps:
        1. With a readable socket, call ``select(1)``.
        2. With nothing ready, poll with a non-positive timeout.
        3. With nothing ready, call ``select(0.25)``; the hook makes the socket
           readable.

    Expected:
        - The first call returns the socket; the second returns nothing;
          neither calls the hook.
        - The third calls the hook with 0.25 and returns the socket.
    """
    reader, writer = socket.socketpair()
    idle = Mock()
    selector = _SimulationSelector(idle)
    try:
        ready = [
            (selector.register(reader, selectors.EVENT_READ), selectors.EVENT_READ)
        ]
        writer.send(b'x')
        assert selector.select(1) == ready
        reader.recv(1)
        assert selector.select(0) == []
        assert selector.select(-1) == []
        idle.assert_not_called()
        idle.side_effect = lambda timeout: writer.send(b'x')
        assert selector.select(0.25) == ready
        idle.assert_called_once_with(0.25)
    finally:
        selector.close()
        reader.close()
        writer.close()


@pytest.fixture
def simulation_loop(monkeypatch):
    clock = Clock()
    clock.now_us = 1234567
    loop = SimulationEventLoop(clock)
    read_time = loop.time
    reads = 0

    def checked_time():
        nonlocal reads
        reads += 1
        assert reads < 400, 'timer made no progress after rounding to microseconds'
        return read_time()

    monkeypatch.setattr(loop, 'time', checked_time)
    try:
        yield loop, clock
    finally:
        loop.close()


@pytest.mark.parametrize('delay_us', [1, 2])
def test_sleep_uses_integer_microseconds_without_accumulating_error(
    simulation_loop, delay_us
):
    """Repeated short sleeps advance by exact integer microseconds.

    Purpose: Verify successive ``asyncio.sleep`` calls of a few microseconds
    advance the bound clock by exact integer multiples with no accumulated
    rounding drift.

    Steps:
        1. On a bound simulation loop, sleep ``delay_us`` microseconds five
           times, recording the elapsed simulation time each round.

    Expected:
        - The observed offsets are ``delay_us * n`` for n in 1..5.
    """
    loop, clock = simulation_loop
    start_us = clock.now_us

    async def scenario():
        observed = []
        for _ in range(5):
            await asyncio.sleep(delay_us / 1_000_000)
            observed.append(clock.now_us - start_us)
        return observed

    assert loop.run_until_complete(scenario()) == [delay_us * n for n in range(1, 6)]


def test_timer_fires_at_deadline_with_large_simulation_time(simulation_loop):
    """A microsecond timer still fires at a very large simulation time.

    Purpose: Verify a 1-us timer scheduled when simulation time is large (where
    asyncio's nanosecond due window would round to zero) still fires exactly one
    microsecond later.

    Steps:
        1. Set the clock to a large microsecond value.
        2. Schedule a 1-us timer that resolves a future and run until done.

    Expected:
        - The clock advanced by exactly one microsecond when the timer fired.
    """
    loop, clock = simulation_loop
    # At this magnitude asyncio's default nanosecond due window rounds to zero.
    clock.now_us = 33_554_432_000_000
    start_us = clock.now_us
    done = loop.create_future()
    timer = loop.call_later(0.000001, done.set_result, None)
    try:
        loop.run_until_complete(done)
        assert clock.now_us == start_us + 1
    finally:
        timer.cancel()


def test_call_at_aligns_a_deadline_after_float_addition(simulation_loop):
    """A deadline rounded above its tick still runs at that tick."""
    loop, clock = simulation_loop
    clock.now_us = 2**31 * MICROSECONDS_PER_SECOND + 6
    delay_us = 7
    deadline_us = clock.now_us + delay_us
    done = loop.create_future()
    timer = loop.call_at(
        loop.time() + delay_us / MICROSECONDS_PER_SECOND,
        lambda: done.set_result(clock.now_us),
    )
    try:
        assert loop.run_until_complete(done) == deadline_us
        assert clock.targets == [deadline_us]
    finally:
        timer.cancel()


@pytest.mark.parametrize('delay', [0.5e-6, 1.5e-6])
def test_simulation_timers_reject_fractional_microseconds(simulation_loop, delay):
    """Reject fractional deadlines through the standard asyncio timer APIs."""
    loop, clock = simulation_loop

    with pytest.raises(ValueError, match='whole-microsecond deadlines'):
        loop.call_at(loop.time() + delay, pytest.fail)
    with pytest.raises(ValueError, match='whole-microsecond deadlines'):
        loop.call_later(delay, pytest.fail)
    with pytest.raises(ValueError, match='whole-microsecond deadlines'):
        loop.run_until_complete(asyncio.sleep(delay))

    assert clock.targets == []


def test_timer_due_now_with_float_roundoff_keeps_current_time(simulation_loop):
    """Run a due timer at its current tick even if its deadline rounded up."""
    loop, clock = simulation_loop
    clock.now_us = 9000
    done = loop.create_future()
    loop.call_at(nextafter(loop.time(), inf), lambda: done.set_result(clock.now_us))

    assert loop.run_until_complete(done) == 9000
    assert clock.targets == []


def test_ready_work_does_not_run_the_next_microsecond_timer_early(simulation_loop):
    """Ready callbacks run at the current time, not the next timer's time.

    Purpose: Verify a ready ``call_soon`` callback executes at the present
    simulation time while a 1-us timer fires only after the clock advances, so
    ready work never borrows a future timer's timestamp.

    Steps:
        1. Schedule a 1-us timer that records the clock, and a ``call_soon``
           callback that records the clock.
        2. Run until the timer completes.

    Expected:
        - The timer observed ``start_us + 1``; the ready callback observed the
          original ``start_us``.
    """
    loop, clock = simulation_loop
    observed = []
    start_us = clock.now_us
    done = loop.create_future()
    loop.call_at(loop.time() + 0.000001, lambda: done.set_result(clock.now_us))
    loop.call_soon(lambda: observed.append(clock.now_us))

    assert loop.run_until_complete(done) == start_us + 1
    assert observed == [start_us]


def test_timeout_and_cancellation_use_integer_microseconds(simulation_loop):
    """Timeouts and sleeps round to integer microseconds; cancelled timers skip.

    Purpose: Verify ``wait_for`` times out after exactly one microsecond, a
    cancelled 1-us timer never fires, and a following 2-us sleep advances to the
    expected integer-microsecond offset.

    Steps:
        1. Arm and immediately cancel a 1-us timer.
        2. ``wait_for`` a never-set event with a 1-us timeout.
        3. Sleep 2 us.

    Expected:
        - ``wait_for`` raises TimeoutError at ``start_us + 1``; the cancelled
          timer does not fire; after the sleep the clock is ``start_us + 3``.
    """
    loop, clock = simulation_loop
    start_us = clock.now_us
    cancelled_callback = Mock()
    cancelled = loop.call_later(0.000001, cancelled_callback)
    cancelled.cancel()

    async def scenario():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), 0.000001)
        assert clock.now_us == start_us + 1
        await asyncio.sleep(0.000002)
        assert clock.now_us == start_us + 3

    loop.run_until_complete(scenario())
    cancelled_callback.assert_not_called()


def test_invalid_step_and_clock_must_advance():
    """The loop rejects a non-positive step and a clock that stalls.

    Expected:
        - Construction with max step 0 raises ``ValueError`` mentioning
          'positive'.
        - An idle step on a clock whose ``advance_to_us`` returns the same
          time raises ``RuntimeError`` mentioning 'did not advance'.
    """
    with pytest.raises(ValueError, match='positive'):
        SimulationEventLoop(Clock(), 0)
    clock = Mock(now_us=0, advance_to_us=Mock(return_value=0))
    loop = SimulationEventLoop(clock)
    try:
        with pytest.raises(RuntimeError, match='did not advance'):
            loop.idle(1)
    finally:
        loop.close()


def test_clock_failure_propagates_and_cancellation_still_finalizes_tasks():
    """A clock failure propagates; cancelled tasks finalize without the clock.

    Purpose: Verify that when ``advance_to_us`` raises while a task waits, the
    error propagates out of the runner, and the runner's cancellation still
    runs the task's ``finally`` without asking the clock for more time.

    Steps:
        1. Make ``advance_to_us`` raise RuntimeError('clock advance failed').
        2. Await a never-completing future in a task with a finalizer.
        3. Close the runner.

    Expected:
        - The RuntimeError propagates from the runner.
        - The finalizer ran, and the clock was called only once.
    """
    clock = Clock()
    finalized = []
    clock.advance_to_us = Mock(side_effect=RuntimeError('clock advance failed'))

    async def exercise():
        try:
            await asyncio.Future()
        finally:
            finalized.append(True)

    with asyncio.Runner(
        loop_factory=functools.partial(SimulationEventLoop, clock)
    ) as runner:
        with pytest.raises(RuntimeError, match='clock advance failed'):
            runner.run(exercise())
    assert finalized == [True]
    clock.advance_to_us.assert_called_once()


def test_cross_thread_callback_waits_for_clock_advance():
    """A callback queued during a clock advance runs after the advance.

    Purpose: Verify that another thread can enqueue a callback while the loop
    is waiting for the clock, and that the callback runs after the advance.

    Steps:
        1. Have another thread enqueue a callback during ``advance_to_us``.
        2. Check the callback is still pending before returning from the advance.
        3. In the loop, drive one short timer.

    Expected:
        - During the advance the recorded events contain only 'queued'.
        - After the advance the recorded order is ['queued', 'callback'].
    """
    events = []
    entered, released = Event(), Event()
    clock = Clock()
    with asyncio.Runner(
        loop_factory=functools.partial(SimulationEventLoop, clock)
    ) as runner:
        loop = runner.get_loop()

        def enqueue_callback():
            assert entered.wait(5)
            loop.call_soon_threadsafe(events.append, 'callback')
            events.append('queued')
            released.set()

        def advance(target):
            entered.set()
            assert released.wait(5)
            assert events == ['queued']
            clock.now_us = target
            return target

        clock.advance_to_us = advance
        thread = Thread(target=enqueue_callback)
        thread.start()

        async def exercise():
            completed = loop.create_future()
            loop.call_later(0.001, completed.set_result, None)
            await completed
            assert events == ['queued', 'callback']

        try:
            runner.run(exercise())
        finally:
            released.set()
            thread.join(5)
            assert not thread.is_alive()
