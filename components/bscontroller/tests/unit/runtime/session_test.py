# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller session startup, Host clock and teardown."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs2g4phy import PhySimulation
from bsclock import AsyncioSimulationEventLoop

from bscontroller.runtime.session import RadioSession


@pytest.fixture
def events():
    return []


@pytest.fixture
def simulation(monkeypatch, tmp_path, events):
    monkeypatch.setattr(PhySimulation, '__enter__', lambda phy: phy)
    monkeypatch.setattr(
        PhySimulation, '__exit__', lambda phy, *_: events.append('PHY stopped')
    )
    phy = PhySimulation('test', log_dir=tmp_path)
    monkeypatch.setattr(
        phy, 'synchronize', Mock(side_effect=lambda: events.append('synchronized'))
    )
    return phy


@pytest.fixture(autouse=True)
def host_clock(monkeypatch, events):
    """A Host clock that grants every target at once and records its lifecycle."""

    class Clock:
        def __init__(self, endpoint):
            self.dev_id = endpoint.dev_id
            self.now_us = 0

        def connect(self):
            events.append('clock connected')

        def synchronize(self):
            events.append('first grant')

        def advance_to_us(self, target_us):
            self.now_us = target_us
            return target_us

        def close(self):
            events.append('clock closed')

    monkeypatch.setattr('bscontroller.runtime.session.BabbleSimClock', Clock)


def worker(*, start=None, stop=None, close=None):
    return SimpleNamespace(
        start=Mock(side_effect=start),
        stop=Mock(side_effect=stop),
        close=Mock(side_effect=close),
    )


def test_session_synchronizes_after_starting_workers_and_closes_them_first(
    simulation, events
):
    controller = worker(
        start=lambda endpoint: events.append(('start', endpoint.dev_id)),
        stop=lambda: events.append('stop'),
        close=lambda: events.append('close'),
    )
    with RadioSession(simulation, [controller]) as session:
        assert session.clock.dev_id == 1
        assert events == [
            ('start', 0),
            'clock connected',
            'synchronized',
            'first grant',
        ]
    # Releasing PHY time lets each worker finish its request before it closes.
    assert events[4:] == ['stop', 'clock closed', 'close', 'PHY stopped']


@pytest.mark.parametrize(
    ('controller_ids', 'clock_id', 'connect_events'),
    [
        ((1, 0), 2, [('second', 0), ('first', 1), 'clock connected']),
        ((1, 2), 0, ['clock connected', ('first', 1), ('second', 2)]),
        ((0, 2), 1, [('first', 0), 'clock connected', ('second', 2)]),
    ],
    ids=['reversed-controllers', 'clock-first', 'clock-between-controllers'],
)
def test_session_connects_reserved_participants_in_phy_order(
    simulation, events, controller_ids, clock_id, connect_events
):
    endpoints = [simulation.add_device() for _ in range(3)]
    controllers = [
        worker(start=lambda endpoint: events.append(('first', endpoint.dev_id))),
        worker(start=lambda endpoint: events.append(('second', endpoint.dev_id))),
    ]
    controller_endpoints = [endpoints[dev_id] for dev_id in controller_ids]
    with RadioSession(
        simulation,
        controllers,
        controller_endpoints=controller_endpoints,
        clock_endpoint=endpoints[clock_id],
    ) as session:
        assert session.controllers == list(
            zip(controller_endpoints, controllers, strict=True)
        )
        assert events == [*connect_events, 'synchronized', 'first grant']


def test_session_runs_the_host_on_its_clock(simulation):
    session = RadioSession(simulation, [worker()])

    async def main():
        loop = asyncio.get_running_loop()
        assert isinstance(loop, AsyncioSimulationEventLoop)
        assert loop.clock is session.clock and loop.max_idle_step_us == 250
        await asyncio.sleep(0.001)
        return session.clock.now_us

    with session:
        assert session.run(main, max_idle_step_us=250) == 1000


def test_session_start_failure_closes_all_workers_and_phy(simulation, events):
    first = worker()
    second = worker(start=RuntimeError('broken worker'))
    session = RadioSession(simulation, [first, second])

    with pytest.raises(RuntimeError, match='broken worker'):
        with session:
            pytest.fail('second worker failed to start')

    first.close.assert_called_once()
    second.close.assert_called_once()
    assert events == ['clock closed', 'PHY stopped']


def test_session_requires_at_least_one_controller(simulation):
    with pytest.raises(ValueError, match='at least one'):
        RadioSession(simulation, [])


def test_session_closes_all_workers_before_phy_even_if_a_worker_fails(
    simulation, events
):
    def broken_close():
        events.append('first')
        raise RuntimeError('broken worker')

    first, second = (
        worker(close=broken_close),
        worker(close=lambda: events.append('second')),
    )
    with pytest.raises(RuntimeError, match='broken worker'):
        with RadioSession(simulation, [first, second]):
            pass
    assert events[-3:] == ['first', 'second', 'PHY stopped']


def test_session_joins_workers_after_clock_close_fails(simulation, events):
    controller = worker(close=lambda: events.append('worker joined'))
    session = RadioSession(simulation, [controller])

    def broken_clock():
        events.append('clock closing')
        raise RuntimeError('clock failed')

    with pytest.raises(RuntimeError, match='clock failed'):
        with session:
            session.clock.close = broken_clock
    assert events[-3:] == ['clock closing', 'worker joined', 'PHY stopped']


def test_session_preserves_body_and_worker_failures(simulation):
    body = ValueError('scenario failed')
    first, second = RuntimeError('radio failed'), OSError('socket failed')
    workers = [worker(close=first), worker(close=second)]
    with pytest.raises(ValueError) as failure:
        with RadioSession(simulation, workers):
            raise body
    assert failure.value is body
    assert all(text in body.__notes__[0] for text in ('Controller 0', 'radio failed'))
    assert all(text in body.__notes__[1] for text in ('Controller 1', 'socket failed'))


def test_session_cleanup_preserves_keyboard_interrupt(simulation, monkeypatch):
    interrupt = KeyboardInterrupt()

    def interrupted_exit(phy, *_):
        raise interrupt

    monkeypatch.setattr(PhySimulation, '__exit__', interrupted_exit)
    with pytest.raises(KeyboardInterrupt) as interrupted:
        with RadioSession(simulation, [worker()]):
            raise ValueError('scenario failed')

    assert interrupted.value is interrupt


def test_session_rejects_endpoint_from_another_simulation_with_same_sim_id(
    tmp_path,
):
    first = PhySimulation('shared', log_dir=tmp_path / 'a')
    second = PhySimulation('shared', log_dir=tmp_path / 'b')
    foreign = first.add_device()

    with pytest.raises(ValueError, match='belong to the simulation'):
        RadioSession(second, [worker()], controller_endpoints=[foreign])
    with pytest.raises(ValueError, match='belong to the simulation'):
        RadioSession(second, [worker()], clock_endpoint=foreign)


def test_session_allows_mixed_reserved_and_auto_allocated_endpoints_from_same_sim(
    simulation,
):
    reserved_ctl = simulation.add_device()
    session = RadioSession(simulation, [worker()], controller_endpoints=[reserved_ctl])
    assert session.controllers[0][0] is reserved_ctl
    assert session.clock.dev_id == 1

    sim2 = PhySimulation('mix2', log_dir=simulation.log_dir / 'mix2')
    reserved_clock = sim2.add_device()
    session2 = RadioSession(sim2, [worker()], clock_endpoint=reserved_clock)
    assert session2.clock.dev_id == 0
    assert session2.controllers[0][0].dev_id == 1


def test_session_on_legacy_bs2g4phy_allows_auto_alloc_and_rejects_reserved(
    tmp_path,
):
    """A legacy PhySimulation without owns_endpoint() still supports default
    auto-allocation, while rejecting unverified reserved endpoints without
    consuming device IDs.
    """
    from bs2g4phy import PhyEndpoint

    class LegacySimulation:
        def __init__(self) -> None:
            self.state_dir = tmp_path / 'shared'
            self.device_count = 0

        def add_device(self) -> PhyEndpoint:
            ep = PhyEndpoint(self.device_count, self.state_dir)
            self.device_count += 1
            return ep

    legacy = LegacySimulation()
    foreign = PhyEndpoint(0, legacy.state_dir)
    with pytest.raises(RuntimeError, match='owns_endpoint'):
        RadioSession(
            legacy,  # type: ignore[arg-type]
            [worker()],
            controller_endpoints=[foreign],
        )
    with pytest.raises(RuntimeError, match='owns_endpoint'):
        RadioSession(
            legacy,  # type: ignore[arg-type]
            [worker()],
            clock_endpoint=foreign,
        )
    assert legacy.device_count == 0

    session = RadioSession(legacy, [worker()])  # type: ignore[arg-type]
    assert session.controllers[0][0].dev_id == 0
    assert session.clock.dev_id == 1
