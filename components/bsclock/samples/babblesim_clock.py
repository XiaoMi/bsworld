# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run asyncio timers on a real BabbleSim device clock."""

import asyncio
from pathlib import Path
from uuid import uuid4

from bs2g4phy import PhySimulation

from bsclock import SimulationEventLoop


async def main(loop: SimulationEventLoop, log_dir: Path) -> None:
    simulation = PhySimulation(f'clock_{uuid4().hex}', log_dir=log_dir)
    clock = simulation.add_clock()
    async with simulation:
        await simulation.synchronize()
        loop.bind_clock(clock)
        try:
            print(f'First PHY grant at {clock.now_us} us')
            await asyncio.sleep(0.005)
            print(f'Sleep completed at {clock.now_us} us')
        finally:
            loop.unbind_clock()


if __name__ == '__main__':
    log_dir = Path('babblesim-clock-logs')
    with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
        runner.run(main(runner.get_loop(), log_dir))
    print(f'PHY log: {log_dir / "phy.log"}')
