# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run integer and asyncio timers on a custom simulation clock."""

import asyncio
import functools
import heapq
import itertools

from bsclock import AsyncioSimulationEventLoop


class EventScheduler:
    """A minimal discrete-event scheduler that is also a ``SimulationClock``.

    ``advance_to_us()`` runs the scheduler's own events up to the target, in
    time order, then grants the target to the event loop.
    """

    def __init__(self):
        self.now_us = 0
        self._events = []
        self._order = itertools.count()

    def schedule(self, time_us, callback):
        heapq.heappush(self._events, (time_us, next(self._order), callback))

    def advance_to_us(self, target_us):
        while self._events and self._events[0][0] <= target_us:
            self.now_us, _, callback = heapq.heappop(self._events)
            callback()
        self.now_us = target_us
        return target_us


async def main(scheduler: EventScheduler) -> None:
    loop = asyncio.get_running_loop()
    assert isinstance(loop, AsyncioSimulationEventLoop)
    start_us = loop.now_us
    scheduler.schedule(
        start_us + 3_000, lambda: print(f'Scheduler event at {scheduler.now_us} us')
    )
    fired = asyncio.Event()
    loop.call_at_us(start_us + 2_000, fired.set)
    await fired.wait()
    print(f'Callback at {scheduler.now_us} us')
    await asyncio.sleep(0.003)
    print(f'Sleep completed at {scheduler.now_us} us')


if __name__ == '__main__':
    scheduler = EventScheduler()
    with asyncio.Runner(
        loop_factory=functools.partial(AsyncioSimulationEventLoop, scheduler)
    ) as runner:
        runner.run(main(scheduler))
