# Copyright 2026 Xiaomi Corporation
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bs2g4phy import simulation_directory
from bsclock import SimulationEventLoop
from bscontroller import ControllerConfig
from tests.unit.helpers import make_env

from bsworld.devices import BSController
from bsworld.interference import (
    StaticAttenuation,
    WlanInterference,
)
from bsworld.topology import BluetoothTopology


def test_add_controller_allocates_bscontroller_with_its_configuration(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")
    config = ControllerConfig(max_connections=2)

    ctl = topo.add_controller(
        public_address="c0:ff:ee:00:00:03", config=config, max_step_us=250
    )

    assert isinstance(ctl, BSController)
    assert ctl is topo.bsim.controllers[0]
    assert ctl.public_address == "C0:FF:EE:00:00:03"
    assert ctl.config is config
    assert ctl.max_step_us == 250
    assert ctl.hci_sock == topo.bsim.socket_dir / "hci0.sock"
    assert ctl.socket_dir.parent == Path("/tmp")
    assert ctl.socket_dir != simulation_directory("sim0")


def test_add_wlan_interference_exposes_full_wlan_parameters(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")

    ref = topo.add_wlan_interference(
        center_freq_mhz=2437.0,
        power_dbm=11.0,
        config_set="VideoConf",
        mod_type="WN20",
        windows=[(5, 10)],
        rand_seed=7,
    )

    assert ref.index == 0
    source = topo.bsim.interference_sources[ref]
    assert isinstance(source, WlanInterference)
    assert source.center_freq_mhz == 2437.0
    assert source.power_dbm == 11.0
    assert source.config_set == "VideoConf"
    assert source.mod_type == "WN20"
    assert source.windows == [(5, 10)]
    assert source.rand_seed == 7


async def test_start_requires_a_controller(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")

    with pytest.raises(RuntimeError, match="at least one BSController"):
        await topo.start()
    # Teardown still has to release whatever the failed start opened.
    await topo.stop()


async def test_start_binds_the_clock_returned_by_the_backend(tmp_path, monkeypatch):
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")
    topo.add_controller()
    loop = asyncio.get_running_loop()
    assert isinstance(loop, SimulationEventLoop)
    clock = SimpleNamespace(now_us=0)

    async def start_backend():
        assert loop.clock is None
        return clock

    monkeypatch.setattr(topo.bsim, "start", start_backend)
    await topo.start()
    try:
        assert loop.clock is clock
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.add_controller()
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.set_channel_attenuation(default_db=50.0)
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.add_burst_interference(2402.0)
    finally:
        await topo.stop()
    assert loop.clock is None


async def test_start_rolls_back_when_second_controller_fails(
    tmp_path, monkeypatch
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    topo.add_controller()
    startup_error = RuntimeError("second Controller failed")
    events = []

    async def enter_phy(simulation):
        simulation.log_dir.mkdir(parents=True)
        events.append("PHY started")
        return simulation

    async def exit_phy(simulation, *_):
        assert topo.bsim.socket_dir.is_dir()
        events.append("PHY stopped")

    class Worker:
        def __init__(self, name, address, **options):
            self.name = name

        async def start(self, endpoint):
            events.append(f"{self.name} started")
            if endpoint.dev_id == 1:
                raise startup_error

        async def close(self):
            events.append(f"{self.name} closed")

    monkeypatch.setattr("bscontroller.RadioController", Worker)
    monkeypatch.setattr("bs2g4phy.PhySimulation.__aenter__", enter_phy)
    monkeypatch.setattr("bs2g4phy.PhySimulation.__aexit__", exit_phy)

    loop = asyncio.get_running_loop()
    assert isinstance(loop, SimulationEventLoop)
    try:
        with pytest.raises(RuntimeError) as failure:
            await topo.start()

        assert failure.value is startup_error
        assert events == [
            "PHY started",
            "hci0 started",
            "hci1 started",
            "hci1 closed",
            "hci0 closed",
            "PHY stopped",
        ]
        assert loop.clock is None
        assert (topo.test_log_dir / "babblesim" / "ellisys.bttrp").is_file()
        assert not topo.bsim.socket_dir.exists()
    finally:
        await topo.stop()


def test_channel_attenuation_keeps_its_own_path_list(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    host, peer = topo.add_controller(), topo.add_controller()
    path = StaticAttenuation(tx=host, rx=peer, attenuation_db=55.0)
    paths = [path]

    topo.set_channel_attenuation(static_paths=paths)
    paths.clear()

    assert topo.bsim.channel_attenuation.static_paths == [path]


async def test_concurrent_starts_share_one_startup(tmp_path, monkeypatch) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def start_backend(*args, **kwargs):
        entered.set()
        await release.wait()

    start = AsyncMock(side_effect=start_backend)
    monkeypatch.setattr(topo.bsim, "start", start)
    first = asyncio.create_task(topo.start())
    await entered.wait()
    second = asyncio.create_task(topo.start())
    try:
        await asyncio.sleep(0)
        assert start.await_count == 1
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.set_channel_attenuation(default_db=50)
    finally:
        release.set()
        try:
            await asyncio.gather(first, second)
        finally:
            await topo.stop()

    assert start.await_count == 1
    with pytest.raises(RuntimeError, match="cannot start a stopped topology"):
        await topo.start()


async def test_cancelled_start_cleans_up_the_backend(tmp_path, monkeypatch) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    registering = asyncio.Event()
    events = []
    monkeypatch.setattr(
        topo.bsim, "finish", AsyncMock(side_effect=lambda: events.append("finish"))
    )

    async def start_backend():
        registering.set()
        try:
            await asyncio.Future()
        finally:
            events.append("connection cancelled")

    monkeypatch.setattr(topo.bsim, "start", start_backend)
    start = asyncio.create_task(topo.start())
    await registering.wait()

    try:
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await start
        assert events == ["connection cancelled", "finish"]
    finally:
        await topo.stop()


async def test_stop_reports_guest_failure_after_releasing_the_topology(
    tmp_path, monkeypatch
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    events = []

    def failed_guest():
        events.append("guest")
        raise TimeoutError("guest stopped responding")

    topo._uml_guests.append(SimpleNamespace(stop=failed_guest))
    topo._event_loop = SimpleNamespace(unbind_clock=lambda: events.append("unbind"))
    monkeypatch.setattr(
        topo.bsim, "finish", AsyncMock(side_effect=lambda: events.append("finish"))
    )

    with pytest.raises(TimeoutError, match="guest stopped responding"):
        await topo.stop()

    assert events == ["guest", "unbind", "finish"]


async def test_stop_releases_other_controllers_and_phy_after_worker_failure(
    tmp_path, monkeypatch
):
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    first = topo.add_controller()
    second = topo.add_controller()
    stop_second = AsyncMock()
    stopped = []

    fail_stop = AsyncMock(side_effect=RuntimeError("worker failed"))
    monkeypatch.setattr(first, "stop", fail_stop)
    monkeypatch.setattr(second, "stop", stop_second)
    monkeypatch.setattr(
        topo.bsim, "finish", AsyncMock(side_effect=lambda: stopped.append("PHY"))
    )
    with pytest.raises(RuntimeError, match="worker failed"):
        await topo.stop()
    stop_second.assert_awaited_once()
    assert stopped == ["PHY"]
    assert not topo.bsim.socket_dir.exists()


async def test_topology_shutdown_detaches_clock_with_a_pending_timer(
    tmp_path, monkeypatch
):
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    loop = asyncio.get_running_loop()
    clock = SimpleNamespace(now_us=50_000)
    monkeypatch.setattr(topo.bsim, "start", AsyncMock(return_value=clock))

    async def close_phy():
        assert loop.clock is None
        await asyncio.sleep(0.001)

    finish = AsyncMock(side_effect=close_phy)
    monkeypatch.setattr(topo.bsim, "finish", finish)
    await topo.start()
    timer = loop.call_later(60, pytest.fail, "simulation timer fired during shutdown")

    try:
        await topo.stop()
        finish.assert_awaited_once()
        assert loop.time() >= 0.05
    finally:
        timer.cancel()


async def test_stop_finalizes_backend_even_if_process_cleanup_fails(
    tmp_path, monkeypatch
) -> None:
    events: list[str] = []
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")

    class FakeProcessManager:
        def cleanup(self) -> None:
            events.append("cleanup")
            raise RuntimeError("cleanup failed")

        def restore_signal_handlers(self) -> None:
            events.append("restore")

    topo.pm = FakeProcessManager()
    monkeypatch.setattr(
        topo.bsim, "finish", AsyncMock(side_effect=lambda: events.append("finish"))
    )

    with pytest.raises(RuntimeError, match="cleanup failed"):
        await topo.stop()

    assert events == ["cleanup", "finish", "restore"]
