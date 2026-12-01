# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Simulation session and optional caller clock ownership."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from traceback import format_exception
from typing import TYPE_CHECKING

from bs2g4phy import PhySimulation

if TYPE_CHECKING:
    from bscontroller.runtime.worker import RadioControllerWorker

__all__ = ['BabbleSimSession']


class BabbleSimSession:
    """Own radio worker threads and optionally bind a standalone Host clock.

    Exported as ``bscontroller.RadioSession``. Pass a ``bs2g4phy.PhySimulation``
    and a nonempty list of ``RadioController`` instances; an empty list raises
    ``ValueError``. Construction reserves one PHY endpoint per Controller with
    ``simulation.add_device()``, in list order, and with ``with_clock=True`` the
    simulation's time-only clock participant (``simulation.clock`` or
    ``simulation.add_clock()``).

    Run the Host inside ``async with RadioSession(simulation, controllers):``.
    Entry starts the PHY, starts every worker, and synchronizes the
    participants. Exit stops the workers, then closes the PHY.

    With ``with_clock=True``, run the session on a ``SimulationEventLoop``: the
    clock is bound to the running loop after synchronization and unbound on
    exit. Set ``with_clock=False`` if the application manages Host timing.
    """

    def __init__(
        self,
        simulation: PhySimulation,
        controllers: list[RadioControllerWorker],
        *,
        with_clock: bool = True,
    ):
        if not controllers:
            raise ValueError('a session requires at least one Controller')
        self.simulation = simulation
        self.controllers = [(simulation.add_device(), worker) for worker in controllers]
        self.clock = (
            (simulation.clock or simulation.add_clock()) if with_clock else None
        )
        self.loop = None
        self._resources = AsyncExitStack()

    async def __aenter__(self):
        loop = asyncio.get_running_loop()
        try:
            await self._resources.enter_async_context(self.simulation)
            # Register all radio participants before requesting the Host's first
            # PHY grant; startup synchronization needs every configured device present.
            for endpoint, worker in self.controllers:
                await worker.start(endpoint)
            await self.simulation.synchronize()
            if self.clock is not None:
                loop.bind_clock(self.clock)
                self.loop = loop
            return self
        except BaseException as error:
            # Cancellation during startup has the same cleanup obligations as an
            # error: workers already started must not keep FIFO endpoints alive.
            await self.__aexit__(type(error), error, error.__traceback__)
            raise

    async def __aexit__(self, exc_type, exc, traceback):
        failures: list[Exception] = []
        primary_error = exc
        try:
            if self.loop is not None:
                try:
                    self.loop.unbind_clock()
                except Exception as error:
                    failures.append(error)
                finally:
                    self.loop = None
            results = await asyncio.gather(
                *(worker.close() for _, worker in self.controllers),
                return_exceptions=True,
            )
            for (endpoint, _), result in zip(self.controllers, results, strict=True):
                if not isinstance(result, BaseException) or result is exc:
                    continue
                if not isinstance(result, Exception):
                    raise result
                result.add_note(f'while closing Controller {endpoint.dev_id}')
                failures.append(result)
        except asyncio.CancelledError as error:
            primary_error = error
            raise
        except Exception as error:
            failures.append(error)
        finally:
            # Keep the Host's PHY grant until every radio has stopped submitting work.
            try:
                if primary_error is not exc:
                    await self._resources.__aexit__(
                        type(primary_error), primary_error, primary_error.__traceback__
                    )
                else:
                    await self._resources.__aexit__(exc_type, exc, traceback)
            except Exception as error:
                failures.append(error)
            if primary_error is not None:
                for failure in failures:
                    primary_error.add_note(
                        'Radio session cleanup failed:\n'
                        + ''.join(format_exception(failure, chain=False)).rstrip()
                    )
        if exc is not None or not failures:
            return
        if len(failures) == 1:
            raise failures[0]
        raise ExceptionGroup('errors while closing the radio session', failures)
