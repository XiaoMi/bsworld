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

import pytest
from bsclock import BabbleSimClock
from bscontroller import RadioController
from tests.unit.helpers import make_env

from bsworld.backends.babblesim import BabbleSimBackend
from bsworld.errors import BSWorldSetupError
from bsworld.interference import StaticAttenuation, TimedAttenuation
from bsworld.topology import BluetoothTopology


def _backend(tmp_path):
    return BabbleSimBackend(
        make_env(tmp_path), "sim", socket_dir=tmp_path, log_dir=tmp_path / "log"
    )


def test_start_reports_missing_phy_as_setup_error(tmp_path):
    backend = _backend(tmp_path)
    backend.add_controller(snoop_dir=tmp_path)

    with pytest.raises(BSWorldSetupError, match="bs_2G4_phy_v1"):
        backend.start()


def test_start_attaches_controllers_and_resolves_topology_paths(tmp_path, monkeypatch):
    topo = BluetoothTopology(make_env(tmp_path), "sim", tmp_path / "log")
    first = topo.add_controller()
    interferer = topo.add_burst_interference(2402.0)
    second = topo.add_controller()
    topo.set_channel_attenuation(
        static_paths=[StaticAttenuation(first, second, 55.0)],
        timed_paths=[TimedAttenuation(interferer, second, [0, 1_000], [60.0, 49.0])],
    )
    events = []

    def enter(simulation):
        events.append("PHY started")
        assert simulation.channel.static_paths == [StaticAttenuation(0, 1, 55.0)]
        assert simulation.channel.timed_paths == [
            TimedAttenuation(3, 1, [0, 1_000], [60.0, 49.0])
        ]
        return simulation

    def synchronize(simulation):
        events.append("synchronized")

    def start(controller, endpoint):
        assert controller.ellisys_capture is not None
        events.append(endpoint.dev_id)

    def finish(simulation, *_):
        events.append("PHY stopped")

    monkeypatch.setattr("bs2g4phy.PhySimulation.__enter__", enter)
    monkeypatch.setattr("bs2g4phy.PhySimulation.__exit__", finish)
    monkeypatch.setattr("bs2g4phy.PhySimulation.synchronize", synchronize)
    monkeypatch.setattr(RadioController, "start", start)
    monkeypatch.setattr(
        BabbleSimClock,
        "connect",
        lambda clock: events.append(f"clock {clock.dev_id} connected"),
    )
    monkeypatch.setattr(
        BabbleSimClock, "synchronize", lambda clock: events.append("first grant")
    )
    backend = topo.bsim
    try:
        assert isinstance(backend.start(), BabbleSimClock)
        with pytest.raises(RuntimeError, match="layout is frozen"):
            backend.add_controller(snoop_dir=tmp_path)
    finally:
        backend.finish()

    assert (backend._simulation.log_dir / "ellisys.bttrp").is_file()
    # The clock joins after the Controllers, and its first grant follows the
    # registration of every participant. Its device ID follows the Controllers
    # and precedes the interferer.
    assert events == [
        "PHY started",
        0,
        1,
        "clock 2 connected",
        "synchronized",
        "first grant",
        "PHY stopped",
    ]


def test_channel_rejects_reference_from_another_topology(tmp_path):
    env = make_env(tmp_path)
    topo = BluetoothTopology(env, "sim", tmp_path / "log")
    peer = topo.add_controller()
    topo.add_burst_interference(2402.0)
    other = BluetoothTopology(env, "other", tmp_path / "other")
    foreign = other.add_burst_interference(2402.0)
    topo.set_channel_attenuation(static_paths=[StaticAttenuation(foreign, peer, 55)])

    with pytest.raises(ValueError, match="outside the topology"):
        topo.bsim.start()


def test_invalid_controller_configuration_does_not_reserve_a_device(tmp_path):
    backend = _backend(tmp_path)

    with pytest.raises(ValueError, match="controller address"):
        backend.add_controller(snoop_dir=tmp_path, public_address="invalid")

    assert backend.add_controller(snoop_dir=tmp_path).controller_dev_id == 0


def test_allocating_a_controller_assigns_its_capture_paths(tmp_path):
    backend = _backend(tmp_path)

    first = backend.add_controller(snoop_dir=tmp_path / "controllers")
    second = backend.add_controller(snoop_dir=tmp_path / "python" / "bumble")

    assert first.hci_snoop_file == tmp_path / "controllers" / "hci0.snoop"
    assert first.rf_pcap_file == tmp_path / "controllers" / "radio0.pcapng"
    assert second.hci_snoop_file == tmp_path / "python" / "bumble" / "hci1.snoop"
    assert second.rf_pcap_file == tmp_path / "python" / "bumble" / "radio1.pcapng"
