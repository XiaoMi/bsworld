# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Drive Python devices on a real BabbleSim PHY.

Each Python device runs its script on its own thread and event loop, as
separate BabbleSim devices do: the PHY advances only once every device has a
request pending.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Coroutine, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from bs2g4phy import NEVER, Modulation, PhyConnection, PhySimulation, Reception

ADDRESS = 0x8E89BED6
FREQUENCY_MHZ = 2402
# The wall-clock watchdog of every exchange, so a failing test cannot hang.
IO_TIMEOUT_SECONDS = 10.0
# Preamble and access address airtime, and octet airtime, per modulation.
TIMING_US = {Modulation.LE_1M: (40, 8), Modulation.LE_2M: (24, 4)}
BITRATE_BPS = {Modulation.LE_1M: 1_000_000, Modulation.LE_2M: 2_000_000}


@contextmanager
def running_phy(
    tmp_path: Path, simulation: PhySimulation | None = None, *, devices: int = 2
) -> Iterator[list[PhyConnection]]:
    """Start a PHY with ``devices`` more Python devices, connected in ID order."""
    if simulation is None:
        simulation = PhySimulation(new_sim_id(), log_dir=tmp_path)
    connections = [simulation.add_device().connection() for _ in range(devices)]
    with simulation:
        try:
            for connection in connections:
                connection.connect()
            simulation.synchronize()
            yield connections
        finally:
            for connection in connections:
                connection.close()


def new_sim_id() -> str:
    return f'bs2g4phy_{uuid.uuid4().hex[:12]}'


Script = tuple[PhyConnection, Coroutine[Any, Any, Any]]


def run_devices(*scripts: Script) -> list:
    """Run each ``(connection, script)`` on its own thread; return the results.

    Raises the first failure, in argument order.
    """
    with devices_running(*scripts) as futures:
        pass
    return [future.result() for future in futures]


@contextmanager
def devices_running(*scripts: Script) -> Iterator[list[Future]]:
    """Start each ``(connection, script)`` on its own thread, until all end.

    A device disconnects when its script ends, so the PHY goes on without it.
    """

    async def run(connection: PhyConnection, script: Coroutine) -> Any:
        try:
            return await script
        finally:
            connection.close()

    with ThreadPoolExecutor(len(scripts)) as pool:
        yield [pool.submit(asyncio.run, run(*script)) for script in scripts]


async def wait(connection: PhyConnection, target_us: int) -> int:
    """Wait for a grant at ``target_us``; return it."""
    await connection.wait(target_us, timeout=IO_TIMEOUT_SECONDS)
    return target_us


async def transmit(
    connection: PhyConnection,
    frame: bytes,
    *,
    start_us: int,
    modulation: Modulation = Modulation.LE_1M,
    power_dbm: float = 0,
    recheck_us: int = NEVER,
    reevaluate: Callable | None = None,
) -> int:
    """Send ``frame`` from ``start_us``; return the PHY's last TX microsecond."""
    async with connection.request(
        timeout=IO_TIMEOUT_SECONDS, recheck_us=recheck_us, reevaluate=reevaluate
    ):
        return await connection.transmit_frame(
            frame,
            start_us=start_us,
            end_us=frame_end_us(frame, start_us, modulation),
            address=ADDRESS,
            modulation=modulation,
            frequency_mhz=FREQUENCY_MHZ,
            power_dbm=power_dbm,
        )


def frame_end_us(
    frame: bytes, start_us: int, modulation: Modulation = Modulation.LE_1M
) -> int:
    address_us, octet_us = TIMING_US[modulation]
    return start_us + address_us + len(frame) * octet_us


async def receive(
    connection: PhyConnection,
    *,
    start_us: int,
    until_us: int,
    modulation: Modulation = Modulation.LE_1M,
    deadline_us: int = NEVER,
    packet_size: tuple[int, int] = (1, 255),
    on_address: Callable[[int], None] = lambda _: None,
    recheck_us: int = NEVER,
    reevaluate: Callable | None = None,
) -> Reception:
    """Search for a frame from ``start_us`` until ``until_us`` and receive it."""
    address_us, octet_us = TIMING_US[modulation]
    async with connection.request(
        timeout=IO_TIMEOUT_SECONDS, recheck_us=recheck_us, reevaluate=reevaluate
    ):
        return await connection.receive_frame(
            start_us=start_us,
            until_us=until_us,
            deadline_us=deadline_us,
            address=ADDRESS,
            modulation=modulation,
            frequency_mhz=FREQUENCY_MHZ,
            sync_us=address_us,
            header_us=2 * octet_us,
            bitrate=BITRATE_BPS[modulation],
            packet_size=packet_size,
            on_address=on_address,
        )
