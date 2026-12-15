# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Wait for an integer microsecond deadline on a real BabbleSim device clock."""

import asyncio
import functools
from pathlib import Path
from uuid import uuid4

from bs2g4phy import PhySimulation

from bsclock import BabbleSimClock, SimulationEventLoop


async def main() -> None:
    loop = asyncio.get_running_loop()
    assert isinstance(loop, SimulationEventLoop)
    print(f'First PHY grant at {loop.now_us} us')
    await loop.sleep_until_us(loop.now_us + 5_000)
    print(f'Sleep completed at {loop.now_us} us')


if __name__ == '__main__':
    log_dir = Path('babblesim-clock-logs')
    simulation = PhySimulation(f'clock_{uuid4().hex}', log_dir=log_dir)
    clock = BabbleSimClock(simulation.add_device())
    # Starting and stopping the PHY happens on wall time; the event loop runs
    # on the PHY clock in between.
    with simulation:
        try:
            clock.connect()
            simulation.synchronize()
            clock.synchronize()
            with asyncio.Runner(
                loop_factory=functools.partial(SimulationEventLoop, clock)
            ) as runner:
                runner.run(main())
        finally:
            # The PHY ends once its last participant leaves.
            clock.close()
    print(f'PHY log: {log_dir / "phy.log"}')
