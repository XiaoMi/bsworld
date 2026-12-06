# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Time grants across participants, and PHY failures, on a real PHY."""

import pytest
from phy_helpers import (
    IO_TIMEOUT_SECONDS,
    devices_running,
    new_sim_id,
    run_devices,
    running_phy,
)

from bs2g4phy import PhySimulation


def test_blocking_and_async_waits_follow_simulation_time(tmp_path) -> None:
    simulation = PhySimulation(new_sim_id(), log_dir=tmp_path)
    device = simulation.add_device().connection()
    blocking = simulation.add_device().connection()
    grants = []

    async def wait_twice():
        for target_us in (500, 2_000):
            await device.wait(target_us, timeout=IO_TIMEOUT_SECONDS)
            # Recorded before the next request, which the PHY needs to go on.
            grants.append(('wait', target_us))

    with simulation:
        device.connect()
        with devices_running((device, wait_twice())) as (waits,):
            try:
                blocking.connect()
                simulation.synchronize()
                for target_us in (1_000, 3_000):
                    blocking.wait_sync(target_us, IO_TIMEOUT_SECONDS)
                    grants.append(('wait_sync', target_us))
            finally:
                blocking.close()
        waits.result()

    assert grants == [
        ('wait', 500),
        ('wait_sync', 1_000),
        ('wait', 2_000),
        ('wait_sync', 3_000),
    ]


def test_phy_failure_reaches_the_devices_and_the_simulation(tmp_path) -> None:
    async def wait_back_in_time(device):
        await device.wait(1_000, timeout=IO_TIMEOUT_SECONDS)
        with pytest.raises(RuntimeError, match='PHY disconnected'):
            await device.wait(500, timeout=IO_TIMEOUT_SECONDS)

    with pytest.raises(RuntimeError, match='PHY exited with status'):
        with running_phy(tmp_path, devices=1) as (device,):
            run_devices((device, wait_back_in_time(device)))

    assert 'has already passed' in (tmp_path / 'phy.log').read_text()
