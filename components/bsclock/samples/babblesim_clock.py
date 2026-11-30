# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run asyncio timers on a real BabbleSim device clock."""

import asyncio
from pathlib import Path
from uuid import uuid4

from bs2g4phy import BabbleSimClock, PhyProcess

from bsclock import SimulationEventLoop


async def main(loop: SimulationEventLoop, state_dir: Path) -> None:
    clock = BabbleSimClock.for_device(state_dir, dev_id=0)
    try:
        await clock.connect()
        clock.advance_to_us(0)
        loop.bind_clock(clock)
        print(f'First PHY grant at {clock.now_us} us')
        await asyncio.sleep(0.005)
        print(f'Sleep completed at {clock.now_us} us')
    finally:
        loop.unbind_clock()
        clock.close()


if __name__ == '__main__':
    log_dir = Path('babblesim-clock-logs')
    with PhyProcess(f'clock_{uuid4().hex}', 1, log_dir=log_dir) as phy:
        with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
            runner.run(main(runner.get_loop(), phy.state_dir))
    print(f'PHY log: {log_dir / "phy.log"}')
