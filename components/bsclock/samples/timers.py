# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run asyncio timers against a clock supplied by the application."""

import asyncio
from dataclasses import dataclass

from bsclock import SimulationEventLoop


@dataclass
class CounterClock:
    now_us: int = 0

    def advance_to_us(self, target_us: int) -> int:
        self.now_us = target_us
        return target_us


async def main(loop: SimulationEventLoop) -> None:
    clock = CounterClock()
    loop.bind_clock(clock)
    try:
        fired = asyncio.Event()
        loop.call_later(0.002, fired.set)
        await fired.wait()
        print(f'Callback at {clock.now_us} us')
        await asyncio.sleep(0.003)
        print(f'Sleep completed at {clock.now_us} us')
    finally:
        loop.unbind_clock()


if __name__ == '__main__':
    with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
        runner.run(main(runner.get_loop()))
