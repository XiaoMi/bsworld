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
from concurrent.futures import Future
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs2g4phy import simulation_directory
from bsclock import AsyncioSimulationEventLoop
from bscontroller import ControllerConfig, RadioSession
from tests.unit.helpers import FakeClock, make_env

from bsworld.devices import BSController
from bsworld.interference import (
    PlaybackInterference,
    StaticAttenuation,
    WlanInterference,
)
from bsworld.topology import SIMULATION_MAX_IDLE_STEP_US, BluetoothTopology


class FakeSession:
    def __init__(self):
        self.clock = FakeClock()

    def run(self, main, *, max_idle_step_us):
        with asyncio.Runner(
            loop_factory=lambda: AsyncioSimulationEventLoop(
                self.clock, max_idle_step_us
            )
        ) as runner:
            return runner.run(main())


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
    assert topo.socket_dir.parent == Path("/tmp")
    assert topo.socket_dir != simulation_directory("sim0")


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

    assert ref in topo.bsim.interference_sources
    source = topo.bsim.interference_sources[ref]
    assert isinstance(source, WlanInterference)
    assert source.center_freq_mhz == 2437.0
    assert source.power_dbm == 11.0
    assert source.config_set == "VideoConf"
    assert source.mod_type == "WN20"
    assert source.windows == [(5, 10)]
    assert source.rand_seed == 7


def test_add_playback_interference_registers_playback_source(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")
    prefix = tmp_path / "trace" / "recorded"

    ref_from_str = topo.add_playback_interference(str(prefix))
    ref_from_path = topo.add_playback_interference(prefix)

    assert ref_from_str in topo.bsim.interference_sources
    assert ref_from_path in topo.bsim.interference_sources
    assert topo.bsim.interference_sources[ref_from_str] == PlaybackInterference(
        input_file=prefix
    )
    assert topo.bsim.interference_sources[ref_from_path] == PlaybackInterference(
        input_file=prefix
    )


async def test_run_requires_a_controller(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")

    with pytest.raises(RuntimeError, match="at least one BSController"):
        await topo.run(lambda: asyncio.sleep(0))


async def test_run_executes_main_in_a_simulation_thread_on_the_topology_clock(
    tmp_path, monkeypatch
):
    topo = BluetoothTopology(make_env(tmp_path), "sim0", tmp_path / "log")
    topo.add_controller()
    session = FakeSession()
    monkeypatch.setattr(topo.bsim, "open_session", lambda: nullcontext(session))

    async def main():
        loop = asyncio.get_running_loop()
        assert isinstance(loop, AsyncioSimulationEventLoop)
        assert loop.clock is session.clock
        assert loop.max_idle_step_us == SIMULATION_MAX_IDLE_STEP_US
        assert threading.current_thread() is not threading.main_thread()
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.add_controller()
        await asyncio.sleep(0.002)
        return session.clock.now_us

    try:
        assert await topo.run(main) == 2_000
        with pytest.raises(RuntimeError, match="runs only once"):
            await topo.run(main)
    finally:
        await topo.stop()


async def test_run_cleans_up_when_session_fails_to_open(tmp_path, monkeypatch) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    controller = topo.add_controller()

    def fail(session):
        raise RuntimeError("broken radio session")

    monkeypatch.setattr(RadioSession, "__enter__", fail)
    with pytest.raises(RuntimeError, match="broken radio session"):
        await topo.run(lambda: asyncio.sleep(0))

    assert (topo.test_log_dir / "babblesim" / "ellisys.bttrp").is_file()
    assert not topo.socket_dir.exists()
    with pytest.raises(RuntimeError, match="not started"):
        controller.post(print)


def test_channel_attenuation_keeps_its_own_path_list(tmp_path) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    host, peer = topo.add_controller(), topo.add_controller()
    path = StaticAttenuation(tx=host, rx=peer, attenuation_db=55.0)
    paths = [path]

    topo.set_channel_attenuation(static_paths=paths)
    paths.clear()

    assert topo.bsim.channel_attenuation.static_paths == [path]


async def test_stop_waits_for_session_startup_when_run_is_cancelled(
    tmp_path, monkeypatch
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    opening = threading.Event()
    release = threading.Event()
    events = []

    @contextmanager
    def open_session():
        opening.set()
        assert release.wait(5)
        try:
            yield FakeSession()
        finally:
            events.append("session closed")

    async def main():
        events.append("main ran")

    monkeypatch.setattr(topo.bsim, "open_session", open_session)
    run = asyncio.create_task(topo.run(main))
    try:
        assert await asyncio.to_thread(opening.wait, 5)
        with pytest.raises(RuntimeError, match="cannot modify a topology"):
            topo.set_channel_attenuation(default_db=50)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
        stopping = asyncio.create_task(topo.stop())
        await asyncio.sleep(0)
        assert not stopping.done()
        assert topo.socket_dir.is_dir()
    finally:
        release.set()
        await topo.stop()
    await stopping
    assert events == ["session closed"]
    assert not topo.socket_dir.exists()


async def test_run_stops_guests_left_open_and_reports_their_failure(
    tmp_path, monkeypatch
) -> None:
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    topo.add_controller()
    monkeypatch.setattr(topo.bsim, "open_session", lambda: nullcontext(FakeSession()))
    events = []

    async def failed_guest():
        events.append(("guest", threading.current_thread() is topo._simulation_thread))
        raise TimeoutError("guest stopped responding")

    async def main():
        topo._uml_guests.append(SimpleNamespace(stop=failed_guest))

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
    running = threading.Event()
    finalizing = threading.Event()
    release: Future[None] = Future()
    events = []

    @contextmanager
    def open_session():
        try:
            yield FakeSession()
        finally:
            events.append("session closed")

    async def main():
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            finalizing.set()
            await asyncio.wrap_future(release)
            events.append("main cancelled")

    monkeypatch.setattr(topo.bsim, "open_session", open_session)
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
        release.set_result(None)
        await topo.stop()
    assert events == ["main cancelled", "session closed"]
    assert not topo._simulation_thread.is_alive()


async def test_stop_restores_signal_handlers_when_process_cleanup_fails(
    tmp_path,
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
    with pytest.raises(RuntimeError, match="cleanup failed"):
        await topo.stop()

    assert events == ["cleanup", "restore"]


async def test_unstarted_topology_stop_does_not_close_active_log_and_rejects_overlap(
    tmp_path, monkeypatch
) -> None:
    from bsworld import log as log_mod

    first = BluetoothTopology(make_env(tmp_path), "sim1", tmp_path / "log1")
    second = BluetoothTopology(make_env(tmp_path), "sim2", tmp_path / "log2")
    unstarted = BluetoothTopology(make_env(tmp_path), "sim3", tmp_path / "log3")
    first.add_controller()
    second.add_controller()
    monkeypatch.setattr(first.bsim, "open_session", lambda: nullcontext(FakeSession()))
    entered = threading.Event()
    release: Future[None] = Future()

    async def main():
        log_mod.log("before-unstarted-stop")
        entered.set()
        await asyncio.wrap_future(release)
        log_mod.log("after-unstarted-stop")

    task = asyncio.create_task(first.run(main))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        await unstarted.stop()
        with pytest.raises(RuntimeError, match="already running"):
            await second.run(lambda: asyncio.sleep(0))
        release.set_result(None)
        await task
    finally:
        await first.stop()
        await second.stop()
        await unstarted.stop()

    log_text = (first.test_log_dir / "bsworld.log").read_text()
    assert "before-unstarted-stop" in log_text
    assert "after-unstarted-stop" in log_text


async def test_sequential_topologies_run_without_waiting_for_first_stop(
    tmp_path, monkeypatch
) -> None:
    from bsworld import log as log_mod

    first = BluetoothTopology(make_env(tmp_path), "seq1", tmp_path / "seq1")
    second = BluetoothTopology(make_env(tmp_path), "seq2", tmp_path / "seq2")
    first.add_controller()
    second.add_controller()
    monkeypatch.setattr(first.bsim, "open_session", lambda: nullcontext(FakeSession()))
    monkeypatch.setattr(second.bsim, "open_session", lambda: nullcontext(FakeSession()))

    async def run_first():
        log_mod.log("first-run")
        return 1

    async def run_second():
        log_mod.log("second-run")
        return 2

    try:
        assert await first.run(run_first) == 1
        # Process-level log, signals, and active slot are already released.
        assert await second.run(run_second) == 2
    finally:
        await first.stop()
        await second.stop()

    assert "first-run" in (first.test_log_dir / "bsworld.log").read_text()
    assert "second-run" not in (first.test_log_dir / "bsworld.log").read_text()
    assert "second-run" in (second.test_log_dir / "bsworld.log").read_text()


async def test_second_topology_runs_after_cancelled_first_is_stopped(
    tmp_path, monkeypatch
) -> None:
    first = BluetoothTopology(make_env(tmp_path), "can1", tmp_path / "can1")
    second = BluetoothTopology(make_env(tmp_path), "can2", tmp_path / "can2")
    first.add_controller()
    second.add_controller()
    running = threading.Event()
    monkeypatch.setattr(first.bsim, "open_session", lambda: nullcontext(FakeSession()))
    monkeypatch.setattr(second.bsim, "open_session", lambda: nullcontext(FakeSession()))

    async def wait_forever():
        running.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(first.run(wait_forever))
    try:
        assert await asyncio.to_thread(running.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await first.stop()
        assert await second.run(lambda: asyncio.sleep(0, result="ok")) == "ok"
    finally:
        await first.stop()
        await second.stop()
