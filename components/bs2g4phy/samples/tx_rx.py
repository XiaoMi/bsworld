# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Send a raw frame between two Python participants on a BabbleSim PHY."""

import asyncio
from pathlib import Path
from uuid import uuid4

from bs2g4phy import NEVER, Modulation, PhyConnection, PhySimulation, RxStatus

ADDRESS = 0x8E89BED6
FREQUENCY_MHZ = 2402
FRAME = bytes.fromhex('0000 555555')
START_US = 100
END_US = START_US + 40 + len(FRAME) * 8


async def transmit(device: PhyConnection) -> int:
    try:
        async with device.request():
            return await device.transmit_frame(
                FRAME,
                start_us=START_US,
                end_us=END_US,
                address=ADDRESS,
                modulation=Modulation.LE_1M,
                frequency_mhz=FREQUENCY_MHZ,
                power_dbm=0,
            )
    finally:
        device.close()


async def receive(device: PhyConnection) -> bytes:
    try:
        async with device.request():
            result = await device.receive_frame(
                start_us=1,
                until_us=250,
                deadline_us=NEVER,
                address=ADDRESS,
                modulation=Modulation.LE_1M,
                frequency_mhz=FREQUENCY_MHZ,
                sync_us=40,
                header_us=16,
                bitrate=1_000_000,
                packet_size=(len(FRAME), len(FRAME)),
                on_address=lambda at_us: print(f'RX matched the address at {at_us} us'),
            )
            if result.status != RxStatus.OK or result.packet != FRAME:
                raise RuntimeError(f'unexpected RX result: {result}')
            return result.packet
    finally:
        device.close()


async def exchange(tx: PhyConnection, rx: PhyConnection) -> None:
    async with asyncio.TaskGroup() as tasks:
        transmit_task = tasks.create_task(transmit(tx))
        receive_task = tasks.create_task(receive(rx))
    print(f'TX ended at {transmit_task.result() + 1} us')
    print(f'RX frame: {receive_task.result().hex()}')


def main(log_dir: Path) -> None:
    simulation = PhySimulation(f'tx_rx_{uuid4().hex}', log_dir=log_dir)
    tx = simulation.add_device().connection()
    rx = simulation.add_device().connection()
    # Starting and stopping the simulation blocks on wall time; the exchange
    # runs on an event loop in between.
    with simulation:
        try:
            tx.connect()
            rx.connect()
            simulation.synchronize()
            asyncio.run(exchange(tx, rx))
        finally:
            tx.close()
            rx.close()


if __name__ == '__main__':
    log_dir = Path('tx-rx-logs')
    main(log_dir)
    print(f'PHY log: {log_dir / "phy.log"}')
