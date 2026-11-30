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
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from tests.unit.helpers import make_env

from bsworld.backends.babblesim import BabbleSimBackend
from bsworld.devices import BSController
from bsworld.errors import BSWorldSetupError
from bsworld.interference import StaticAttenuation, TimedAttenuation
from bsworld.topology import BluetoothTopology


async def test_start_reports_missing_phy_as_setup_error(tmp_path):
    backend = BabbleSimBackend(make_env(tmp_path), "sim", socket_dir=tmp_path)
    backend.add_controller()

    with pytest.raises(BSWorldSetupError, match="bs_2G4_phy_v1"):
        await backend.start()


async def test_start_attaches_controllers_and_resolves_topology_paths(
    tmp_path, monkeypatch
):
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    first = topo.add_controller()
    interferer = topo.add_burst_interference(2402.0)
    second = topo.add_controller()
    topo.set_channel_attenuation(
        static_paths=[StaticAttenuation(first, second, 55.0)],
        timed_paths=[TimedAttenuation(interferer, second, [0, 1_000], [60.0, 49.0])],
    )
    events = []
    clock = SimpleNamespace(now_us=0)

    async def enter(simulation):
        events.append("PHY started")
        assert simulation.clock_dev_id == 2
        assert simulation.channel.static_paths == [StaticAttenuation(0, 1, 55.0)]
        assert simulation.channel.timed_paths == [
            TimedAttenuation(3, 1, [0, 1_000], [60.0, 49.0])
        ]
        return simulation

    async def synchronize(simulation):
        events.append("synchronized")
        return clock

    async def start(controller, *, ellisys_capture):
        assert ellisys_capture is not None
        events.append(controller.controller_dev_id)

    async def finish(simulation, *_):
        assert (simulation.log_dir / "ellisys.bttrp").is_file()
        events.append("PHY stopped")

    monkeypatch.setattr("bs2g4phy.PhySimulation.__aenter__", enter)
    monkeypatch.setattr("bs2g4phy.PhySimulation.__aexit__", finish)
    monkeypatch.setattr("bs2g4phy.PhySimulation.synchronize", synchronize)
    monkeypatch.setattr(BSController, "start", start)
    backend = topo.bsim
    try:
        assert await backend.start() is clock
        with pytest.raises(RuntimeError, match="layout is frozen"):
            backend.add_controller()
    finally:
        await backend.finish()

    assert events == ["PHY started", 0, 1, "synchronized", "PHY stopped"]


async def test_channel_rejects_reference_from_another_topology(tmp_path):
    env = make_env(tmp_path)
    topo = BluetoothTopology(env, "sim", tmp_path / "log")
    peer = topo.add_controller()
    topo.add_burst_interference(2402.0)
    other = BluetoothTopology(env, "other", tmp_path / "other")
    foreign = other.add_burst_interference(2402.0)
    topo.set_channel_attenuation(static_paths=[StaticAttenuation(foreign, peer, 55)])

    with pytest.raises(ValueError, match="outside the topology"):
        await topo.bsim.start()


def test_invalid_controller_configuration_does_not_reserve_a_device(tmp_path):
    backend = BabbleSimBackend(make_env(tmp_path), "sim", socket_dir=tmp_path)

    with pytest.raises(ValueError, match="controller address"):
        backend.add_controller(public_address="invalid")

    assert backend.add_controller().controller_dev_id == 0


async def test_stop_controllers_reports_all_shutdown_failures(tmp_path, monkeypatch):
    backend = BabbleSimBackend(make_env(tmp_path), "sim", socket_dir=tmp_path)
    errors = [RuntimeError("worker failed"), OSError("capture failed")]
    for error in errors:
        controller = backend.add_controller()
        monkeypatch.setattr(controller, "stop", AsyncMock(side_effect=error))

    with pytest.raises(ExceptionGroup) as caught:
        await backend.stop_controllers()

    assert list(caught.value.exceptions) == errors


def test_allocating_a_controller_assigns_its_capture_paths(tmp_path):
    env = make_env(tmp_path)
    backend = BabbleSimBackend(env, "sim", socket_dir=tmp_path)

    default = backend.add_controller()
    located = backend.add_controller(snoop_dir=tmp_path / "python" / "bumble")

    assert default.hci_snoop_file == env.log_dir / "controllers" / "hci0.snoop"
    assert default.rf_pcap_file == env.log_dir / "controllers" / "radio0.pcapng"
    assert located.hci_snoop_file == tmp_path / "python" / "bumble" / "hci1.snoop"
    assert located.rf_pcap_file == tmp_path / "python" / "bumble" / "radio1.pcapng"
