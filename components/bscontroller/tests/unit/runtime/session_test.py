# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller session startup, clock binding and teardown."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from bs2g4phy import PhySimulation

from bscontroller.runtime.session import BabbleSimSession


@pytest.fixture
def simulation(monkeypatch, tmp_path):
    async def enter(phy):
        return phy

    async def exit(phy, *_):
        if phy.clock is not None:
            phy.clock.close()

    monkeypatch.setattr(PhySimulation, '__aenter__', enter)
    monkeypatch.setattr(PhySimulation, '__aexit__', exit)
    phy = PhySimulation('test', log_dir=tmp_path)
    monkeypatch.setattr(phy, 'synchronize', AsyncMock())
    return phy


def worker(*, start=None, close=None):
    return SimpleNamespace(
        start=AsyncMock(side_effect=start), close=AsyncMock(side_effect=close)
    )


async def test_session_reuses_the_host_loop_without_a_clock(simulation):
    controller = worker()
    loop = asyncio.get_running_loop()
    async with BabbleSimSession(simulation, [controller], with_clock=False) as session:
        assert asyncio.get_running_loop() is loop
        assert session.clock is None and session.loop is None
        endpoint, _ = session.controllers[0]
        controller.start.assert_awaited_once_with(endpoint)
    controller.close.assert_awaited_once()
    simulation.synchronize.assert_awaited_once()


async def test_session_binds_after_synchronization(monkeypatch, simulation):
    events = []
    controller = worker(
        start=lambda endpoint: events.append(('start', endpoint.dev_id)),
        close=lambda: events.append('stop'),
    )
    session = BabbleSimSession(simulation, [controller])
    simulation.synchronize.side_effect = lambda: events.append('synchronized')
    session.clock.close = lambda: events.append('release')
    loop = asyncio.get_running_loop()

    def bind(clock):
        assert clock is simulation.clock
        events.append('bind')

    monkeypatch.setattr(loop, 'bind_clock', bind, raising=False)
    monkeypatch.setattr(
        loop, 'unbind_clock', lambda: events.append('unbind'), raising=False
    )
    async with session:
        assert session.loop is loop
        assert events == [('start', 0), 'synchronized', 'bind']

    assert events == [('start', 0), 'synchronized', 'bind', 'unbind', 'stop', 'release']


async def test_session_start_failure_closes_all_workers_and_phy(simulation):
    first = worker()
    second = worker(start=RuntimeError('broken worker'))
    session = BabbleSimSession(simulation, [first, second])
    session.clock.close = Mock()

    with pytest.raises(RuntimeError, match='broken worker'):
        async with session:
            pytest.fail('second worker failed to start')

    first.close.assert_awaited_once()
    second.close.assert_awaited_once()
    session.clock.close.assert_called_once()
    simulation.synchronize.assert_not_awaited()


def test_session_requires_at_least_one_controller(simulation):
    with pytest.raises(ValueError, match='at least one'):
        BabbleSimSession(simulation, [])


async def test_session_closes_all_workers_before_phy_even_if_a_worker_fails(simulation):
    events = []

    def broken_close():
        events.append('first')
        raise RuntimeError('broken worker')

    first, second = (
        worker(close=broken_close),
        worker(close=lambda: events.append('second')),
    )
    clock = simulation.add_clock()
    clock.close = lambda: events.append('release')
    with pytest.raises(RuntimeError, match='broken worker'):
        async with BabbleSimSession(simulation, [first, second], with_clock=False):
            pass
    assert events == ['first', 'second', 'release']


async def test_session_preserves_body_and_worker_failures(simulation):
    body = ValueError('scenario failed')
    first, second = RuntimeError('radio failed'), OSError('socket failed')
    workers = [worker(close=first), worker(close=second)]
    with pytest.raises(ValueError) as failure:
        async with BabbleSimSession(simulation, workers, with_clock=False):
            raise body
    assert failure.value is body
    assert all(text in body.__notes__[0] for text in ('Controller 0', 'radio failed'))
    assert all(text in body.__notes__[1] for text in ('Controller 1', 'socket failed'))


async def test_session_worker_failure_preserves_task_cancellation(simulation):
    controller = worker(close=RuntimeError('radio failed'))
    entered = asyncio.Event()

    async def scenario():
        async with BabbleSimSession(simulation, [controller], with_clock=False):
            entered.set()
            await asyncio.Future()

    task = asyncio.create_task(scenario())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await task
    assert task.cancelled()
    assert 'radio failed' in cancelled.value.__notes__[0]


async def test_session_timeout_during_cleanup_overrides_body_error(simulation):
    timeout = asyncio.timeout(None)

    async def close_worker():
        timeout.reschedule(asyncio.get_running_loop().time())
        await asyncio.Future()

    controller = worker()
    controller.close = close_worker
    clock = simulation.add_clock()
    clock.close = Mock(side_effect=OSError('clock close failed'))
    body_error = ValueError('scenario failed')
    with pytest.raises(TimeoutError) as timed_out:
        async with (
            timeout,
            BabbleSimSession(simulation, [controller], with_clock=False),
        ):
            raise body_error

    clock.close.assert_called_once()
    # Python 3.11's asyncio.timeout uses implicit exception chaining.
    cancelled = timed_out.value.__cause__ or timed_out.value.__context__
    assert isinstance(cancelled, asyncio.CancelledError)
    assert cancelled.__context__ is body_error
    assert 'clock close failed' in cancelled.__notes__[0]


@pytest.mark.parametrize('stage', ['unbind', 'close'])
async def test_session_cleanup_preserves_keyboard_interrupt(simulation, stage):
    interrupt = KeyboardInterrupt()
    controller = worker()
    clock = simulation.add_clock()
    clock.close = Mock(side_effect=interrupt if stage == 'close' else None)
    loop = SimpleNamespace(
        unbind_clock=Mock(side_effect=interrupt if stage == 'unbind' else None),
    )
    with pytest.raises(KeyboardInterrupt) as interrupted:
        async with BabbleSimSession(
            simulation, [controller], with_clock=False
        ) as session:
            session.loop = loop
            raise ValueError('scenario failed')

    assert interrupted.value is interrupt
    clock.close.assert_called_once()
