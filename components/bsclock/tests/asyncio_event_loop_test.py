# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Asyncio timing and dispatch on an external simulation clock."""

import asyncio
import functools
import select
import selectors
import socket
from contextvars import Context, ContextVar
from math import inf, nextafter
from threading import Event, Thread
from unittest.mock import Mock
from weakref import ref

import pytest

from bsclock import MICROSECONDS_PER_SECOND, AsyncioSimulationEventLoop
from bsclock.asyncio_adapter._dispatch import _SimulationSelector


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
        loop_factory=functools.partial(AsyncioSimulationEventLoop, clock)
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

    class Loop(AsyncioSimulationEventLoop):
        def idle(self, timeout_us):
            if not observed:
                self.call_soon(observed.append, (clock.now_us, timeout_us))
                return
            super().idle(timeout_us)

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
            loop_factory=functools.partial(AsyncioSimulationEventLoop, Clock())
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


def test_due_timer_uses_overridden_time_and_does_not_enter_subclass_idle():
    clock = Clock()

    class Loop(AsyncioSimulationEventLoop):
        ahead_us = 0

        @property
        def now_us(self):
            return self.clock.now_us + self.ahead_us

        def idle(self, timeout_us):
            pytest.fail('a due integer timer must run before entering idle')

    with asyncio.Runner(loop_factory=lambda: Loop(clock)) as runner:
        loop = runner.get_loop()
        assert loop.now_us == 0 and loop.time() == 0
        done = loop.create_future()
        loop.call_at_us(1_000, lambda: done.set_result(loop.now_us))
        loop.ahead_us = 1_500

        assert loop.time() == 0.0015
        assert loop.run_until_complete(done) == 1_500
    assert clock.targets == []


@pytest.mark.parametrize(
    'timeout_us,step_us',
    [
        (None, 1000),
        (2_000, 1_000),
        (2, 2),
        (0, 0),
    ],
)
def test_idle_advances_bounded_simulation_time(timeout_us, step_us):
    """An idle loop advances simulation time by the bounded step.

    Purpose: Verify ``idle_step_us`` is the max step cut at a shorter
    integer-microsecond timeout, and that the default ``idle`` advances the
    clock by it.

    Expected:
        - ``idle_step_us`` is the full step for None or large timeouts, the
          integer timeout otherwise, and 0 for a timer due now.
        - The clock advanced once by that step, or not at all for 0.
    """
    clock = Clock()
    loop = AsyncioSimulationEventLoop(clock, 1000)
    try:
        assert loop.idle_step_us(timeout_us) == step_us
        loop.idle(timeout_us)
    finally:
        loop.close()
    assert clock.targets == ([step_us] if step_us else [])


def test_uses_simulation_time_is_a_read_only_marker():
    """The loop marks itself for libraries that do not import bsclock.

    Purpose: Verify ``uses_simulation_time`` is True and read-only on a
    simulation loop, and that a ``getattr`` probe is False on a plain loop.
    """
    loop = AsyncioSimulationEventLoop(Clock())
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
        - The third calls the hook and returns the socket.
    """
    reader, writer = socket.socketpair()
    idle = Mock()
    enqueue_due = Mock()
    selector = _SimulationSelector(idle, enqueue_due)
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

        def advance():
            writer.sendall(b'x')
            return True

        idle.side_effect = advance
        assert selector.select(0.25) == ready
        idle.assert_called_once_with()
        assert enqueue_due.call_count == 4
    finally:
        selector.close()
        reader.close()
        writer.close()


def test_idle_waiter_uses_the_initial_io_poll_as_its_cutoff(monkeypatch):
    clock = Clock()
    observed = []
    inject_after_poll = False
    sent_late_io = False
    poll = selectors.DefaultSelector.select

    def poll_with_late_io(selector, timeout):
        nonlocal inject_after_poll, sent_late_io
        ready = poll(selector, timeout)
        if inject_after_poll and not ready:
            inject_after_poll = False
            sent_late_io = True
            writer.sendall(b'l')
            observed.append('late I/O arrives')
        elif sent_late_io and any(key.fileobj is reader for key, _ in ready):
            observed.append('late I/O polled')
        return ready

    monkeypatch.setattr(selectors.DefaultSelector, 'select', poll_with_late_io)
    reader, writer = socket.socketpair()
    with (
        reader,
        writer,
        asyncio.Runner(
            loop_factory=functools.partial(AsyncioSimulationEventLoop, clock)
        ) as runner,
    ):
        loop = runner.get_loop()
        finished = loop.create_future()

        def on_readable():
            nonlocal inject_after_poll
            if reader.recv(1) == b'e':
                observed.append('ready I/O')
                inject_after_poll = True
            else:
                observed.append('late I/O')
                loop.remove_reader(reader)
                finished.set_result(None)

        loop.add_reader(reader, on_readable)
        writer.sendall(b'e')
        loop.when_idle().add_done_callback(lambda _: observed.append('idle'))
        loop.run_until_complete(finished)

    assert observed == [
        'ready I/O',
        'late I/O arrives',
        'idle',
        'late I/O polled',
        'late I/O',
    ]
    assert clock.targets == []


@pytest.mark.parametrize('deadline_us', [0, 1], ids=['now', 'after-grant'])
def test_due_timer_precedes_io_from_the_same_poll(deadline_us):
    reader, writer = socket.socketpair()

    class SocketClock(Clock):
        def advance_to_us(self, target_us):
            granted = super().advance_to_us(target_us)
            writer.sendall(b'x')
            return granted

    clock = SocketClock()
    observed = []
    with (
        reader,
        writer,
        asyncio.Runner(
            loop_factory=functools.partial(AsyncioSimulationEventLoop, clock)
        ) as runner,
    ):
        loop = runner.get_loop()
        received = loop.create_future()

        def on_readable():
            reader.recv(1)
            loop.remove_reader(reader)
            observed.append(('io', clock.now_us))
            received.set_result(None)

        loop.add_reader(reader, on_readable)
        if deadline_us == 0:
            writer.sendall(b'x')
        loop.call_soon(lambda: observed.append(('ready', clock.now_us)))
        loop.call_at_us(deadline_us, lambda: observed.append(('timer', clock.now_us)))

        loop.run_until_complete(received)

    assert observed == [('ready', 0), ('timer', deadline_us), ('io', deadline_us)]
    assert clock.targets == ([deadline_us] if deadline_us else [])


@pytest.fixture
def simulation_loop(monkeypatch):
    clock = Clock()
    clock.now_us = 1234567
    loop = AsyncioSimulationEventLoop(clock)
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


def test_integer_timers_keep_adjacent_microseconds_distinct(simulation_loop):
    loop, clock = simulation_loop
    start_us = 2**33 * MICROSECONDS_PER_SECOND + 6
    clock.now_us = start_us
    observed = []
    done = loop.create_future()
    loop.call_at_us(start_us + 2, done.set_result, None)
    loop.call_at_us(start_us + 1, lambda: observed.append(clock.now_us))
    loop.call_at_us(start_us + 2, lambda: observed.append(clock.now_us))

    assert (start_us + 1) / MICROSECONDS_PER_SECOND == (
        (start_us + 2) / MICROSECONDS_PER_SECOND
    )
    loop.run_until_complete(done)

    assert observed == [start_us + 1, start_us + 2]
    assert clock.targets == observed


def test_integer_timers_run_in_order_with_asyncio_timers(simulation_loop):
    loop, clock = simulation_loop
    start_us = clock.now_us
    observed = []

    def record(name):
        observed.append((name, clock.now_us - start_us))

    async def exercise():
        loop.call_at_us(start_us - 1, record, 'past')
        loop.call_at_us(start_us + 1, record, 'first')
        loop.call_at_us(start_us + 1, record, 'second')
        loop.call_at_us(start_us + 2, pytest.fail, 'cancelled integer timer').cancel()
        loop.call_later(3.4e-6, record, 'asyncio')
        await loop.sleep_until_us(start_us + 4)

    loop.run_until_complete(exercise())

    assert observed[:3] == [('past', 0), ('first', 1), ('second', 1)]
    ((kind, elapsed_us),) = observed[3:]
    assert kind == 'asyncio'
    assert elapsed_us == pytest.approx(3.4, abs=1)


def test_timer_registration_checks_callback_thread_and_closed_loop():
    async def coroutine_callback():
        pass

    with asyncio.Runner(
        loop_factory=lambda: AsyncioSimulationEventLoop(Clock()), debug=True
    ) as runner:
        loop = runner.get_loop()
        with pytest.raises(
            TypeError, match='coroutines cannot be used with call_at_us'
        ):
            loop.call_at_us(1, coroutine_callback)
        with pytest.raises(TypeError, match='a callable object was expected'):
            loop.call_at_us(1, None)

        async def exercise():
            with pytest.raises(RuntimeError, match='Non-thread-safe operation'):
                await asyncio.to_thread(loop.call_later, 0, pytest.fail)
            assert loop.next_deadline_us() is None

        runner.run(exercise())

    with pytest.raises(RuntimeError, match='Event loop is closed'):
        loop.call_at(0, pytest.fail)


def test_asyncio_handles_use_one_queue_and_cancel_by_identity(simulation_loop):
    loop, clock = simulation_loop
    loop.set_debug(True)
    start_us = clock.now_us
    done = loop.create_future()
    marker = ContextVar('timer_context', default='caller')
    context = Context()
    context.run(marker.set, 'callback')

    def callback():
        done.set_result((clock.now_us, marker.get()))

    async def exercise():
        deadline = (start_us + 3) / MICROSECONDS_PER_SECOND
        async with asyncio.timeout(20e-6):
            assert loop.next_deadline_us() == start_us + 20
            first = loop.call_at(deadline, callback, context=context)
            second = loop.call_at(deadline, callback, context=context)
            assert first == second and first is not second
            assert isinstance(second, asyncio.TimerHandle)
            assert second.when() == deadline
            first.cancel()
            first.cancel()
            assert not second.cancelled()
            assert loop.next_deadline_us() == start_us + 3
            assert await done == (start_us + 3, 'callback')
            assert loop.next_deadline_us() == start_us + 20
        assert loop.next_deadline_us() is None
        assert marker.get() == 'caller'

    loop.run_until_complete(exercise())


def test_due_asyncio_timer_can_be_cancelled_by_an_earlier_timer(simulation_loop):
    loop, clock = simulation_loop
    deadline_us = clock.now_us + 1
    done = loop.create_future()
    loop.call_at_us(deadline_us, lambda: cancelled.cancel())
    cancelled = loop.call_at(
        deadline_us / MICROSECONDS_PER_SECOND,
        pytest.fail,
        'cancelled timer ran',
    )
    loop.call_at_us(deadline_us, done.set_result, None)

    loop.run_until_complete(done)

    assert cancelled.cancelled()
    assert clock.targets == [deadline_us]


def test_sleep_until_us_rejects_fractional_deadlines_and_cancels(simulation_loop):
    loop, clock = simulation_loop
    start_us = clock.now_us

    async def exercise():
        with pytest.raises(TypeError, match='deadline_us must be an integer'):
            loop.call_at_us(start_us + 0.5, pytest.fail)
        task = loop.create_task(loop.sleep_until_us(start_us + 1))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await loop.sleep_until_us(start_us + 2)

    loop.run_until_complete(exercise())
    assert clock.targets == [start_us + 2]


def test_cancelling_an_integer_timer_releases_its_context_immediately(simulation_loop):
    loop, clock = simulation_loop
    start_us = clock.now_us
    near = loop.create_future()
    loop.call_at_us(start_us + 1, near.set_result, None)
    retained = ContextVar('retained')

    class Payload:
        pass

    payload = Payload()
    probe = ref(payload)
    token = retained.set(payload)
    try:
        timer = loop.call_at_us(start_us + 10, pytest.fail, 'cancelled timer ran')
        timer.cancel()
        timer.cancel()
        assert timer.cancelled()
    finally:
        retained.reset(token)
    del timer, payload

    assert probe() is None
    assert clock.targets == []
    loop.run_until_complete(near)
    assert clock.targets == [start_us + 1]


@pytest.mark.parametrize(
    ('seconds', 'offset_us', 'delay_us'), [(0, 0, 0.0005), (2**31, 6, 7)]
)
def test_asyncio_float_timers_make_progress(
    simulation_loop, seconds, offset_us, delay_us
):
    loop, clock = simulation_loop
    start_us = seconds * MICROSECONDS_PER_SECOND + offset_us
    clock.now_us = start_us

    loop.run_until_complete(asyncio.sleep(delay_us / MICROSECONDS_PER_SECOND))

    assert 0 < clock.now_us - start_us <= delay_us + 1


@pytest.mark.parametrize('seconds,offset_us', [(2**31, 0), (2**32, 11), (2**33, 1)])
def test_asyncio_absolute_deadline_at_large_simulation_time(
    simulation_loop, seconds, offset_us
):
    loop, clock = simulation_loop
    now_us = seconds * MICROSECONDS_PER_SECOND + offset_us
    clock.now_us = now_us
    due = loop.create_future()
    later = loop.create_future()
    now = loop.time()
    loop.call_at(now, lambda: due.set_result(clock.now_us))
    loop.call_at(nextafter(now, inf), lambda: later.set_result(clock.now_us))

    assert loop.run_until_complete(due) == now_us
    assert clock.targets == []
    assert not later.done()
    assert loop.run_until_complete(later) > now_us


def test_future_float_deadline_keeps_its_tick_at_large_simulation_time(simulation_loop):
    loop, clock = simulation_loop
    base_us = 2**32 * MICROSECONDS_PER_SECOND
    clock.now_us = base_us + 6
    target_us = base_us + 11
    done = loop.create_future()
    loop.call_at(
        target_us / MICROSECONDS_PER_SECOND, lambda: done.set_result(loop.now_us)
    )

    assert loop.run_until_complete(done) == target_us
    assert clock.targets == [target_us]


def test_asyncio_absolute_deadline_uses_the_same_tick_from_different_times(
    simulation_loop,
):
    loop, clock = simulation_loop
    clock.now_us = 0
    observed = []
    when = 2.5e-6

    async def exercise():
        loop.call_at(when, lambda: observed.append(clock.now_us))
        await loop.sleep_until_us(1)
        loop.call_at(when, lambda: observed.append(clock.now_us))
        await loop.sleep_until_us(2)
        loop.call_at(when, lambda: observed.append(clock.now_us))
        await loop.sleep_until_us(4)

    loop.run_until_complete(exercise())
    assert observed == [3, 3, 3]


def test_overdue_float_and_integer_deadlines_keep_deadline_order(simulation_loop):
    loop, clock = simulation_loop
    clock.now_us = 20
    observed = []
    loop.call_at(15e-6, observed.append, 15)
    loop.call_at(10e-6, observed.append, 10)
    loop.call_at_us(12, observed.append, 12)

    loop.run_until_complete(asyncio.sleep(0))

    assert observed == [10, 12, 15]
    assert clock.targets == []


def test_asyncio_relative_delay_is_rounded_before_adding_to_clock(simulation_loop):
    loop, clock = simulation_loop
    clock.now_us = 5
    done = loop.create_future()
    delay = 2e-6
    when = loop.time() + delay

    timer = loop.call_later(delay, lambda: done.set_result(clock.now_us))

    assert timer.when() == when
    assert loop.run_until_complete(done) == 7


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
    loop.call_at_us(start_us + 1, lambda: done.set_result(clock.now_us))
    loop.call_soon(lambda: observed.append(clock.now_us))

    assert loop.run_until_complete(done) == start_us + 1
    assert observed == [start_us]


def test_invalid_step_and_clock_must_advance():
    """The loop rejects a non-positive step and a clock that stalls.

    Expected:
        - Construction with max step 0 raises ``ValueError`` mentioning
          'positive'.
        - An idle step on a clock whose ``advance_to_us`` returns the same
          time raises ``RuntimeError`` mentioning 'did not advance'.
    """
    with pytest.raises(ValueError, match='positive'):
        AsyncioSimulationEventLoop(Clock(), 0)
    clock = Mock(now_us=0, advance_to_us=Mock(return_value=0))
    loop = AsyncioSimulationEventLoop(clock)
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
        loop_factory=functools.partial(AsyncioSimulationEventLoop, clock)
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
        loop_factory=functools.partial(AsyncioSimulationEventLoop, clock)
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


def test_dispatch_idle_work_subclass_contract():
    """Subclasses override ``_dispatch_idle_work`` after delegating to super().

    Purpose: Pin the cross-package extension contract used by downstream
    subclasses (such as BSController): base idle waiters run before subclass
    idle work, and returning True keeps simulation time at the current tick
    without calling ``idle()``.
    """
    clock = Clock()
    events = []

    class SubclassLoop(AsyncioSimulationEventLoop):
        def __init__(self):
            super().__init__(clock, max_idle_step_us=1_000)
            self.extra_work = []
            self.idle_calls = []

        def _dispatch_idle_work(self) -> bool:
            if super()._dispatch_idle_work():
                return True
            if self.extra_work:
                fn = self.extra_work.pop(0)
                self.call_soon(fn)
                return True
            return False

        def idle(self, timeout_us: int | None) -> None:
            self.idle_calls.append((self.now_us, timeout_us))
            super().idle(timeout_us)

    with asyncio.Runner(loop_factory=SubclassLoop) as runner:
        loop = runner.get_loop()

        async def exercise():
            waiter = loop.when_idle()
            waiter.add_done_callback(lambda _: events.append(('waiter', loop.now_us)))
            loop.extra_work.append(lambda: events.append(('subclass', loop.now_us)))
            done = loop.create_future()
            loop.call_at_us(500, lambda: done.set_result(loop.now_us))
            assert await done == 500

        runner.run(exercise())

    assert events == [('waiter', 0), ('subclass', 0)]
    assert loop.idle_calls == [(0, 500)]
    assert clock.targets == [500]
