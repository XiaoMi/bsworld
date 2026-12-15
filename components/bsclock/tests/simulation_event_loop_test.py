# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The synchronous event loop operates directly on integer simulation ticks."""

import pytest

from bsclock import SimulationEventLoop


class Clock:
    def __init__(self, now_us=0):
        self.now_us = now_us
        self.targets = []

    def advance_to_us(self, target_us):
        self.targets.append(target_us)
        self.now_us = target_us
        return target_us


def test_adjacent_deadlines_and_fifo_beyond_float_precision():
    start_us = 2**54
    clock = Clock(start_us)
    loop = SimulationEventLoop(clock)
    observed = []

    def record(label):
        observed.append((label, loop.now_us))

    loop.call_at_us(start_us + 2, record, 'later')
    loop.call_at_us(start_us + 1, record, 'first')
    loop.call_at_us(start_us + 1, record, 'second')

    assert loop.next_deadline_us() == start_us + 1
    loop.idle()
    loop.run_due()
    assert observed == [('first', start_us + 1), ('second', start_us + 1)]

    assert loop.next_deadline_us() == start_us + 2
    loop.idle()
    loop.run_due()
    assert observed[-1] == ('later', start_us + 2)
    assert clock.targets == [start_us + 1, start_us + 2]
    assert loop.next_deadline_us() is None


def test_idle_step_honors_the_cap_timeout_and_next_deadline():
    clock = Clock()
    loop = SimulationEventLoop(clock, max_idle_step_us=3)
    observed = []
    loop.call_at_us(7, lambda: observed.append(loop.now_us))

    assert loop.idle_step_us() == 3
    loop.idle()
    assert loop.idle_step_us(2) == 2
    loop.idle(2)
    assert loop.idle_step_us(100) == 2
    loop.idle(100)
    assert loop.idle_step_us() == 0
    loop.idle()

    assert clock.targets == [3, 5, 7]
    assert not observed
    loop.run_due()
    assert observed == [7]


def test_cancelling_a_timer_removes_its_deadline():
    clock = Clock()
    loop = SimulationEventLoop(clock)
    cancelled = loop.call_at_us(1, pytest.fail, 'cancelled timer ran')
    observed = []
    loop.call_at_us(4, lambda: observed.append(loop.now_us))
    assert loop.next_deadline_us() == 1

    cancelled.cancel()
    cancelled.cancel()
    assert loop.next_deadline_us() == 4

    loop.idle()
    loop.run_due()
    assert observed == [4]
    assert clock.targets == [4]
    assert loop.next_deadline_us() is None
