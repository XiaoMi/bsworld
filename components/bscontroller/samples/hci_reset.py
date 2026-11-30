# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Send one H4 command to a simulated Controller over a Unix socket."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from bs2g4phy import ChannelAttenuation, PhySimulation

from bscontroller import RadioController, RadioSession, SimulationEventLoop


async def reset(sim_id: str, socket_path: Path) -> None:
    controller = RadioController(
        'controller', 'F0:F1:F2:F3:F4:01', hci_socket=socket_path
    )
    simulation = PhySimulation(
        sim_id,
        log_dir=socket_path.parent,
        channel=ChannelAttenuation(default_attenuation_db=45),
    )
    async with RadioSession(simulation, [controller]):
        reader, writer = await asyncio.open_unix_connection(socket_path)
        try:
            writer.write(bytes.fromhex('01 03 0C 00'))  # H4 command, HCI Reset
            await writer.drain()
            async with asyncio.timeout(1):
                response = await reader.readexactly(7)
            if response != bytes.fromhex('04 0E 04 01 03 0C 00'):
                raise RuntimeError(f'unexpected HCI response: {response.hex()}')
            print(f'HCI Reset Command Complete: {response.hex(" ")}')
        finally:
            writer.close()
            await writer.wait_closed()


if __name__ == '__main__':
    sim_id = f'hci_reset_{uuid4().hex}'
    with TemporaryDirectory(prefix='bsc-hci-') as directory:
        root = Path(directory)
        with asyncio.Runner(loop_factory=SimulationEventLoop) as runner:
            runner.run(reset(sim_id, root / 'controller.sock'))
