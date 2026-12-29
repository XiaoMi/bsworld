# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""A simulation session: the PHY, its Controller workers and the Host clock."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Sequence
from contextlib import ExitStack
from functools import partial
from traceback import format_exception
from typing import Any, TypeVar

from bs2g4phy import PhyEndpoint, PhySimulation
from bsclock import AsyncioSimulationEventLoop, BabbleSimClock

from bscontroller.runtime.worker import DEFAULT_INBOX_POLL_US, RadioController

__all__ = ['RadioSession']

T = TypeVar('T')


class RadioSession:
    """Start a PHY with radio worker threads and a Host clock.

    Pass a ``bs2g4phy.PhySimulation`` and a nonempty list of
    ``RadioController`` instances; an empty list raises
    ``ValueError``. Construction reserves one PHY endpoint per Controller with
    ``simulation.add_device()``, in list order, and one more for the Host's
    ``bsclock.BabbleSimClock``, ``session.clock``.
    A topology that already laid out its participants can pass reserved
    ``controller_endpoints`` in Controller order and a ``clock_endpoint``.

    Entering ``with RadioSession(simulation, controllers) as session:`` starts
    the PHY, connects the workers and Host clock in PHY device ID order, and
    waits for the initial clock grant on wall time. Then run the Host on
    ``session.clock``, for example with ``session.run(main)``. Exit stops the
    workers, then closes the PHY.
    """

    def __init__(
        self,
        simulation: PhySimulation,
        controllers: Sequence[RadioController],
        *,
        controller_endpoints: Sequence[PhyEndpoint] | None = None,
        clock_endpoint: PhyEndpoint | None = None,
    ):
        if not controllers:
            raise ValueError('a session requires at least one Controller')
        if controller_endpoints is not None and len(controller_endpoints) != len(
            controllers
        ):
            raise ValueError('supply one endpoint per Controller')
        reserved = tuple(controller_endpoints or ())
        if clock_endpoint is not None:
            reserved += (clock_endpoint,)
        if reserved:
            owns_endpoint = getattr(simulation, 'owns_endpoint', None)
            if owns_endpoint is None:
                raise RuntimeError(
                    'passing reserved endpoints requires bs2g4phy with '
                    'PhySimulation.owns_endpoint()'
                )
            if any(not owns_endpoint(endpoint) for endpoint in reserved):
                raise ValueError('all endpoints must belong to the simulation')
            if len({endpoint.dev_id for endpoint in reserved}) != len(reserved):
                raise ValueError('each participant requires a distinct endpoint')

        self.simulation = simulation
        if controller_endpoints is None:
            controller_endpoints = [simulation.add_device() for _ in controllers]
        resolved_clock = clock_endpoint or simulation.add_device()
        all_endpoints = (*controller_endpoints, resolved_clock)
        if len({endpoint.dev_id for endpoint in all_endpoints}) != len(all_endpoints):
            raise ValueError('each participant requires a distinct endpoint')
        self.controllers = list(zip(controller_endpoints, controllers, strict=True))
        self.clock = BabbleSimClock(resolved_clock)
        self._resources = ExitStack()
        self._entered = False
        self._running = False

    def __enter__(self) -> RadioSession:
        if self._entered:
            raise RuntimeError('the radio session can only be entered once')
        self._entered = True
        try:
            self._resources.enter_context(self.simulation)
            # The PHY opens participant FIFOs in device ID order.
            connect_by_id: dict[int, Callable[[], None]] = {
                self.clock.dev_id: self.clock.connect
            }
            for endpoint, worker in self.controllers:
                connect_by_id[endpoint.dev_id] = partial(worker.start, endpoint)
            for dev_id in sorted(connect_by_id):
                connect_by_id[dev_id]()
            self.simulation.synchronize()
            self.clock.synchronize()
            self._running = True
            return self
        except BaseException as error:
            self.__exit__(type(error), error, error.__traceback__)
            raise

    def run(
        self,
        main: Callable[[], Coroutine[Any, Any, T]],
        *,
        max_idle_step_us: int = DEFAULT_INBOX_POLL_US,
    ) -> T:
        """Run ``main()`` in an ``AsyncioSimulationEventLoop`` on the session clock.

        ``max_idle_step_us`` caps how far the clock can advance between polls
        for messages and I/O when no timer is due sooner. It defaults to the
        Controllers' ``DEFAULT_INBOX_POLL_US``.
        """
        if not self._running:
            raise RuntimeError('the radio session is not running')
        factory = partial(AsyncioSimulationEventLoop, self.clock, max_idle_step_us)
        with asyncio.Runner(loop_factory=factory) as runner:
            return runner.run(main())

    def __exit__(self, exc_type, exc, traceback) -> None:
        self._running = False
        failures: list[BaseException] = []

        def attempt(operation: Callable[[], None], context: str) -> None:
            try:
                operation()
            except BaseException as error:
                error.add_note(context)
                failures.append(error)

        # Request every stop, release the clock's grant, then join each worker.
        for endpoint, worker in self.controllers:
            attempt(worker.stop, f'while stopping Controller {endpoint.dev_id}')
        attempt(self.clock.close, 'while closing the Host clock')
        for endpoint, worker in self.controllers:
            attempt(worker.close, f'while closing Controller {endpoint.dev_id}')
        try:
            self._resources.__exit__(exc_type, exc, traceback)
        except BaseException as error:
            failures.append(error)
        interrupt = next(
            (failure for failure in failures if isinstance(failure, KeyboardInterrupt)),
            None,
        )
        if interrupt is not None and interrupt is not exc:
            raise interrupt
        if exc is not None:
            for failure in failures:
                if failure is not exc:
                    exc.add_note(
                        'Radio session cleanup failed:\n'
                        + ''.join(format_exception(failure, chain=False)).rstrip()
                    )
        if exc is not None or not failures:
            return
        if len(failures) == 1:
            raise failures[0]
        raise BaseExceptionGroup('errors while closing the radio session', failures)
