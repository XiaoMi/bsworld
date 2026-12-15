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
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs2g4phy import simulation_directory
from bsclock import AsyncioSimulationEventLoop
from bscontroller import ControllerConfig
from tests.unit.helpers import FakeClock, make_env

from bsworld.devices import BSController
from bsworld.interference import (
    StaticAttenuation,
    WlanInterference,
)
from bsworld.topology import SIMULATION_MAX_IDLE_STEP_US, BluetoothTopology


def test_add_controller_allocates_bscontroller_with_its_configuration(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")
    config = ControllerConfig(max_connections=2)

    ctl = topo.add_controller(
        public_address="c0:ff:ee:00:00:03",
        config=config,
        inbox_poll_us=250,
    )

    assert isinstance(ctl, BSController)
    assert ctl is topo.bsim.controllers[0]
    assert ctl.public_address == "C0:FF:EE:00:00:03"
    assert ctl.config is config
    assert ctl.inbox_poll_us == 250
    assert topo.bsim.socket_dir.parent == Path("/tmp")
    assert topo.bsim.socket_dir != simulation_directory("sim0")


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


async def test_run_executes_main_in_a_simulation_thread_on_the_topology_clock(
    tmp_path, monkeypatch
):
    """main() runs on the topology clock, 100 ms at a time when idle.

    It reaches the Hosts only through messages to their Controllers' threads,
    so it reads their replies once per thread sync step.
    """
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")
    topo.add_controller()
    clock = FakeClock()
    monkeypatch.setattr(topo.bsim, "start", lambda: clock)
    pytest_loop = asyncio.get_running_loop()
    assert not isinstance(pytest_loop, AsyncioSimulationEventLoop)

    async def main():
        loop = asyncio.get_running_loop()
        assert isinstance(loop, AsyncioSimulationEventLoop) and loop.clock is clock
        assert loop.max_idle_step_us == SIMULATION_MAX_IDLE_STEP_US
        assert threading.current_thread() is not threading.main_thread()
        await asyncio.sleep(0.002)
        return clock.now_us

    with pytest.raises(RuntimeError, match="start the topology"):
        await topo.run(main)
    await topo.start()
    try:
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.add_controller()
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.set_channel_attenuation(default_db=50.0)
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.add_burst_interference(2402.0)
        assert await topo.run(main) == 2_000
        with pytest.raises(RuntimeError, match="runs only once"):
            await topo.run(main)
    finally:
        await topo.stop()


async def test_start_rolls_back_when_second_controller_fails(
    tmp_path, monkeypatch
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    controllers = [topo.add_controller(), topo.add_controller()]
    startup_error = RuntimeError("second Controller failed")
    events = []

    def enter_phy(simulation):
        simulation.log_dir.mkdir(parents=True)
        events.append("PHY started")
        return simulation

    def exit_phy(simulation, *_):
        assert topo.bsim.socket_dir.is_dir()
        events.append("PHY stopped")

    class Worker:
        def __init__(self, name, address, **options):
            self.name = name

        def start(self, endpoint):
            events.append(f"{self.name} started")
            if endpoint.dev_id == 1:
                raise startup_error

        def stop(self):
            pass

        def close(self):
            events.append(f"{self.name} closed")

    monkeypatch.setattr("bscontroller.RadioController", Worker)
    monkeypatch.setattr("bs2g4phy.PhySimulation.__enter__", enter_phy)
    monkeypatch.setattr("bs2g4phy.PhySimulation.__exit__", exit_phy)

    try:
        with pytest.raises(RuntimeError) as failure:
            await topo.start()

        assert failure.value is startup_error
        assert events == [
            "PHY started",
            "hci0 started",
            "hci1 started",
            "hci0 closed",
            "hci1 closed",
            "PHY stopped",
        ]
        assert (topo.test_log_dir / "babblesim" / "ellisys.bttrp").is_file()
        assert not topo.bsim.socket_dir.exists()
        for controller in controllers:
            with pytest.raises(RuntimeError, match="not started"):
                controller.post(print)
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
    entered = threading.Event()
    release = threading.Event()

    def start_backend():
        entered.set()
        assert release.wait(5)

    start = Mock(side_effect=start_backend)
    monkeypatch.setattr(topo.bsim, "start", start)
    first = asyncio.create_task(topo.start())
    assert await asyncio.to_thread(entered.wait, 5)
    second = asyncio.create_task(topo.start())
    try:
        await asyncio.sleep(0)
        assert start.call_count == 1
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.set_channel_attenuation(default_db=50)
    finally:
        release.set()
        try:
            await asyncio.gather(first, second)
        finally:
            await topo.stop()

    assert start.call_count == 1
    with pytest.raises(RuntimeError, match="cannot start a stopped topology"):
        await topo.start()


@pytest.mark.parametrize("cancel_twice", [False, True])
async def test_cancelled_start_cleans_up_after_the_blocking_start(
    tmp_path, monkeypatch, cancel_twice
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    registering = threading.Event()
    release = threading.Event()
    events = []
    monkeypatch.setattr(
        topo.bsim, "finish", Mock(side_effect=lambda: events.append("finish"))
    )

    def start_backend():
        registering.set()
        assert release.wait(5)
        events.append("start returned")

    monkeypatch.setattr(topo.bsim, "start", start_backend)
    start = asyncio.create_task(topo.start())
    assert await asyncio.to_thread(registering.wait, 5)

    try:
        start.cancel()
        await asyncio.sleep(0.01)
        # Cleanup waits for the start it cannot interrupt.
        assert events == []
        if cancel_twice:
            start.cancel()
            with pytest.raises(asyncio.CancelledError):
                await start
            assert events == []
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await start
        await topo.stop()
        assert events == ["start returned", "finish"]
    finally:
        release.set()
        await topo.stop()


async def test_run_stops_guests_left_open_and_reports_their_failure(
    tmp_path, monkeypatch
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    monkeypatch.setattr(topo.bsim, "start", FakeClock)
    events = []

    async def failed_guest():
        events.append(("guest", threading.current_thread() is topo._simulation_thread))
        raise TimeoutError("guest stopped responding")

    async def main():
        topo._uml_guests.append(SimpleNamespace(stop=failed_guest))

    await topo.start()
    try:
        with pytest.raises(TimeoutError, match="guest stopped responding"):
            await topo.run(main)
        assert events == [("guest", True)]
    finally:
        await topo.stop()


async def test_cancelled_run_cancels_main_and_stop_waits_for_it(
    tmp_path, monkeypatch
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    monkeypatch.setattr(topo.bsim, "start", FakeClock)
    monkeypatch.setattr(topo.bsim, "finish", Mock())
    running = threading.Event()
    finalizing = threading.Event()
    release = threading.Event()
    events = []

    async def main():
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            finalizing.set()
            assert await asyncio.to_thread(release.wait, 5)
            events.append("main cancelled")

    await topo.start()
    run = asyncio.create_task(topo.run(main))
    try:
        assert await asyncio.to_thread(running.wait, 5)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
        assert await asyncio.to_thread(finalizing.wait, 5)
        stopping = asyncio.create_task(topo.stop())
        await asyncio.sleep(0)
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stopping
    finally:
        release.set()
        await topo.stop()
    assert events == ["main cancelled"]
    topo.bsim.finish.assert_called_once()
    assert not topo._simulation_thread.is_alive()


async def test_stop_restores_signal_handlers_when_process_cleanup_fails(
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
        topo.bsim, "finish", Mock(side_effect=lambda: events.append("finish"))
    )

    with pytest.raises(RuntimeError, match="cleanup failed"):
        await topo.stop()

    assert events == ["finish", "cleanup", "restore"]
