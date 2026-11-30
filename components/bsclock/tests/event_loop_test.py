# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Asyncio timing and dispatch on an external simulation clock."""

import asyncio
import selectors
import socket
import time
from math import inf, nextafter
from threading import Event, Thread
from unittest.mock import Mock

import pytest

from bsclock import SimulationEventLoop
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

    Purpose: Verify that with a bound clock, ``asyncio.sleep`` advances in
    bounded microsecond steps, ``wait_for`` times out on simulation time,
    socket reads of ready data do not advance the clock, and unbinding restores
    wall-clock time.

    Steps:
        1. Bind a clock to the loop; check ``time()`` is 0 and that re-binding
           raises.
        2. Sleep 25 ms and verify the step schedule and total.
        3. Time out a never-set event after 5 ms.
        4. Read ready bytes from a socket pair and confirm no clock advance.
        5. Unbind and check ``time()`` tracks wall time.

    Expected:
        - Sleep advances in <=1000-us steps to 0.025 s; a second bind raises
          'already bound'; ``wait_for`` raises TimeoutError; the socket read
          returns the data with the clock unchanged; after unbind ``time()``
          continues from the last simulation instant.
    """
    clock = Clock()
    with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
        loop = runner.get_loop()
        loop.bind_clock(clock)
        assert loop.time() == 0
        with pytest.raises(RuntimeError, match='already bound'):
            loop.bind_clock(Clock())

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
        loop.unbind_clock()
        assert loop.time() >= clock.now_us / 1_000_000


def test_idle_hook_runs_work_before_the_next_timer():
    """An idle hook can schedule work at the current time before a timer."""
    clock = Clock()
    observed = []

    def on_idle(deadline_us):
        if observed:
            return False
        loop.call_soon(lambda: observed.append((clock.now_us, deadline_us)))
        return True

    async def exercise():
        await asyncio.sleep(0.0005)

    with asyncio.Runner(
        loop_factory=lambda: SimulationEventLoop(on_idle=on_idle)
    ) as runner:
        loop = runner.get_loop()
        loop.bind_clock(clock)
        try:
            runner.run(exercise())
            assert observed == [(0, 500)]
            assert clock.now_us == 500
        finally:
            loop.unbind_clock()


@pytest.mark.parametrize(
    'timeout,target',
    [(None, 1000), (0.002, 1000), (nextafter(1e-6, inf), 1), (0.000002, 2)],
)
def test_idle_selector_advances_bounded_simulation_time(timeout, target):
    """An idle selector advances simulation time by the bounded step.

    Purpose: Verify ``_SimulationSelector`` with no ready I/O advances the bound clock
    by at most its max step, honoring a shorter requested timeout rounded to
    whole microseconds, so idle waits move simulation time deterministically.

    Steps:
        1. Build a selector over a delegate that reports no ready events, with a
           1000-us max step, and attach a recording clock.
        2. Call ``select`` with the parametrized timeout.

    Expected:
        - ``select`` returns no events and the clock advanced once to the
          expected target (full step for None/large, rounded microseconds
          otherwise).
    """
    delegate = Mock(spec=selectors.BaseSelector)
    delegate.select.return_value = []
    selector = _SimulationSelector(delegate, 1000)
    clock = selector.clock = Clock()
    assert selector.select(timeout) == []
    assert clock.targets == [target]


def test_ready_io_and_nonblocking_polls_never_advance_time():
    """Ready I/O and non-blocking polls leave simulation time unchanged.

    Purpose: Verify ``_SimulationSelector`` does not advance the clock when the
    delegate already has ready I/O, nor on a non-blocking (timeout 0) poll, so
    pending work runs before time moves.

    Steps:
        1. With ready I/O reported, call ``select(1)``.
        2. With no ready I/O, poll with a non-positive timeout.

    Expected:
        - The first call returns the ready events; the second returns none.
        - The clock recorded no advances.
    """
    delegate = Mock(spec=selectors.BaseSelector)
    delegate.select.return_value = [('ready', selectors.EVENT_READ)]
    selector = _SimulationSelector(delegate, 1000)
    clock = selector.clock = Clock()
    assert selector.select(1) == delegate.select.return_value
    delegate.select.return_value = []
    assert selector.select(0) == []
    assert selector.select(-1) == []
    assert clock.targets == []


def test_unbound_selector_keeps_wall_clock_wait():
    """An unbound selector delegates the wait unchanged to wall time.

    Purpose: Verify that without a bound clock, ``_SimulationSelector.select`` passes
    the timeout straight through to the delegate, preserving normal wall-clock
    waiting.

    Steps:
        1. Build a selector with no clock bound and call ``select(0.25)``.

    Expected:
        - The delegate's ``select`` was called once with 0.25.
    """
    delegate = Mock(spec=selectors.BaseSelector)
    _SimulationSelector(delegate, 1000).select(0.25)
    delegate.select.assert_called_once_with(0.25)


@pytest.fixture
def simulation_loop(monkeypatch):
    loop = SimulationEventLoop()
    clock = Clock()
    clock.now_us = 1234567
    loop.bind_clock(clock)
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
        loop.unbind_clock()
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


@pytest.mark.parametrize('delay', [0, 1])
def test_clock_binding_rejects_active_timers_without_changing_them(
    simulation_loop, delay
):
    """Binding a clock is refused while wall timers are active, leaving them intact.

    Purpose: Verify ``bind_clock`` refuses when a non-cancelled wall-clock timer
    is still armed (so wall and simulation time cannot mix), does not disturb
    that timer, and succeeds once the timer is cancelled.

    Steps:
        1. Unbind the clock, arm a cancelled timer and an active timer, and
           record the active timer's deadline.
        2. Attempt ``bind_clock``.
        3. Cancel the active timer and bind again.

    Expected:
        - The first bind raises RuntimeError 'active timers'; the clock stays
          unbound and the active timer's deadline and state are unchanged.
        - After cancelling, binding succeeds and ``time()`` matches the clock.
    """
    loop, clock = simulation_loop
    loop.unbind_clock()
    cancelled = loop.call_later(0, pytest.fail, 'cancelled wall timer fired')
    cancelled.cancel()
    timer = loop.call_later(delay, pytest.fail, 'wall timer crossed clock binding')
    deadline = timer.when()

    with pytest.raises(RuntimeError, match='active timers'):
        loop.bind_clock(clock)
    assert loop.clock is None
    assert timer.when() == deadline
    assert not timer.cancelled()

    timer.cancel()
    loop.bind_clock(clock)
    assert loop.time() == clock.now_us / 1_000_000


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


def test_unbind_preserves_timer_and_timeout_deadlines():
    """Existing simulation timers keep their remaining delays on wall time."""
    with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
        loop = runner.get_loop()
        clock = Clock()
        loop.bind_clock(clock)
        delayed = loop.call_later(3600, pytest.fail, 'simulation timer fired early')

        async def exercise():
            timeout = asyncio.timeout(0.02)
            async with timeout:
                loop.unbind_clock()
                clock.advance_to_us = Mock(side_effect=RuntimeError('clock is closed'))
                assert loop.clock is None
                assert delayed.when() == 3600
                assert timeout.when() == 0.02
                await asyncio.Future()

        start = time.monotonic()
        with pytest.raises(TimeoutError):
            runner.run(exercise())
        assert time.monotonic() - start >= 0.015
        assert not delayed.cancelled()
        clock.advance_to_us.assert_not_called()


def test_invalid_step_and_clock_must_advance():
    """The selector rejects a non-positive step and a clock that stalls.

    Purpose: Verify ``_SimulationSelector`` requires a positive max step, and that an
    idle select raises if the bound clock fails to advance when asked to.

    Steps:
        1. Construct a selector with max step 0.
        2. Build a valid selector, bind a clock whose ``advance_to_us`` returns
           the same time, and call ``select(1)``.

    Expected:
        - Construction raises ``ValueError`` mentioning 'positive'.
        - The idle select raises ``RuntimeError`` mentioning 'did not advance'.
    """
    delegate = Mock(spec=selectors.BaseSelector)
    delegate.select.return_value = []
    with pytest.raises(ValueError, match='positive'):
        _SimulationSelector(delegate, 0)
    selector = _SimulationSelector(delegate, 1000)
    selector.clock = Mock(now_us=0, advance_to_us=Mock(return_value=0))
    with pytest.raises(RuntimeError, match='did not advance'):
        selector.select(1)


class WallClock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


def realtime_selector(monkeypatch, wall, waits):
    """A real-time selector whose delegate records waits and lets wall time pass."""

    def select(timeout):
        waits.append(timeout)
        wall.now += timeout or 0
        return []

    monkeypatch.setattr('bsclock.event_loop.time.monotonic', wall)
    delegate = Mock(spec=selectors.BaseSelector)
    delegate.select.side_effect = select
    selector = _SimulationSelector(delegate, 1000, realtime=True)
    selector.clock = Clock()
    return selector


def test_realtime_selector_holds_each_step_to_wall_clock(monkeypatch):
    """A real-time selector waits on wall time before each simulation step.

    Purpose: Verify that with ``realtime=True`` an idle select waits on the
    delegate until wall-clock time reaches the next simulation time, then
    advances the clock, so simulation time follows wall-clock time.

    Steps:
        1. Build a real-time selector with a 1000-us step over a delegate that
           reports no I/O and lets the waited wall time pass.
        2. Call ``select(None)`` three times.

    Expected:
        - The clock advanced to 1000, 2000 and 3000 us.
        - Before each step the delegate waited 1 ms of wall time.
    """
    wall, waits = WallClock(), []
    selector = realtime_selector(monkeypatch, wall, waits)
    for _ in range(3):
        assert selector.select(None) == []
    assert selector.clock.targets == [1000, 2000, 3000]
    assert [round(wait, 6) for wait in waits if wait] == [0.001] * 3


def test_realtime_selector_does_not_catch_up_after_falling_behind(monkeypatch):
    """A real-time selector that falls behind continues from now.

    Purpose: Verify that when wall-clock time has already passed the next
    simulation time, the selector advances without waiting and then paces later
    steps from the current wall time, instead of running fast to catch up.

    Steps:
        1. Take one paced step, then move wall time 50 ms ahead.
        2. Call ``select(None)`` twice more.

    Expected:
        - The late step advanced without a wall-clock wait.
        - The following step waited a full 1 ms again.
    """
    wall, waits = WallClock(), []
    selector = realtime_selector(monkeypatch, wall, waits)
    selector.select(None)
    wall.now += 0.05
    waits.clear()
    selector.select(None)
    assert [wait for wait in waits if wait] == []
    selector.select(None)
    assert [round(wait, 6) for wait in waits if wait] == [0.001]
    assert selector.clock.targets == [1000, 2000, 3000]


def test_realtime_selector_returns_io_ready_during_the_wait(monkeypatch):
    """I/O that becomes ready during the wall-clock wait runs at the current time.

    Purpose: Verify that a real-time selector returns I/O that becomes ready
    while it waits for wall-clock time, without advancing simulation time.

    Steps:
        1. Build a real-time selector whose delegate reports one ready event
           during the wall-clock wait.
        2. Call ``select(None)``.

    Expected:
        - ``select`` returns the ready event.
        - The clock did not advance.
    """
    monkeypatch.setattr('bsclock.event_loop.time.monotonic', WallClock())
    event = (Mock(), selectors.EVENT_READ)
    delegate = Mock(spec=selectors.BaseSelector)
    delegate.select.side_effect = lambda timeout: [event] if timeout else []
    selector = _SimulationSelector(delegate, 1000, realtime=True)
    selector.clock = Clock()
    assert selector.select(None) == [event]
    assert selector.clock.targets == []


def test_clock_failure_unbinds_loop_so_runner_can_finalize_tasks():
    """A clock failure unbinds the loop so the runner can finalize cleanly.

    Purpose: Verify that when the bound clock's ``advance_to_us`` raises inside
    a running task, the error propagates out of the runner, the loop unbinds its
    clock, and the task's ``finally`` still runs so cleanup is not lost.

    Steps:
        1. Bind a clock, arm a timer, and make ``advance_to_us`` raise
           RuntimeError('clock advance failed').
        2. Await a never-completing future in a task with a finalizer.

    Expected:
        - The RuntimeError propagates from the runner.
        - The clock is unbound, the timer callback is discarded, and the
          finalizer ran.
    """
    clock = Clock()
    finalized = []
    timer_callback = Mock()
    with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
        loop = runner.get_loop()
        loop.bind_clock(clock)
        timer = loop.call_later(1, timer_callback)
        clock.advance_to_us = Mock(side_effect=RuntimeError('clock advance failed'))

        async def exercise():
            try:
                await asyncio.Future()
            finally:
                finalized.append(True)

        with pytest.raises(RuntimeError, match='clock advance failed'):
            runner.run(exercise())
        assert loop.clock is None
        assert timer.cancelled()
    assert finalized == [True]
    timer_callback.assert_not_called()


def test_cross_thread_callback_waits_for_clock_advance():
    """A callback queued during a clock advance runs after the advance.

    Purpose: Verify that another thread can enqueue a callback while the loop
    is waiting for the clock, and that the callback runs after the advance.

    Steps:
        1. Have another thread enqueue a callback during ``advance_to_us``.
        2. Check the callback is still pending before returning from the advance.
        3. In the loop, bind the clock and drive one short timer, then unbind.

    Expected:
        - During the advance the recorded events contain only 'queued'.
        - After the advance the recorded order is ['queued', 'callback'].
    """
    events = []
    entered, released = Event(), Event()
    clock = Clock()
    with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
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
            loop.bind_clock(clock)
            completed = loop.create_future()
            loop.call_later(0.001, completed.set_result, None)
            await completed
            loop.unbind_clock()
            assert events == ['queued', 'callback']

        try:
            runner.run(exercise())
        finally:
            released.set()
            thread.join(5)
            assert not thread.is_alive()
