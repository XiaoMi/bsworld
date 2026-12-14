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
"""Controller configuration and the worker it hands to the radio session."""

from __future__ import annotations

from datetime import datetime

import pytest
from bs2g4phy import PhySimulation
from bscontroller import EllisysCapture

from bsworld.devices import BSController


def _controller(tmp_path, *, simulation=None, **options):
    return BSController(
        simulation or PhySimulation("sim", log_dir=tmp_path),
        capture_dir=tmp_path / "bscontroller",
        **options,
    )


class Worker:
    instances = []

    def __init__(self, name, address, **options):
        self.name = name
        self.address = address
        self.options = options
        # A distinct worker default detects defaults duplicated by the adapter.
        self.inbox_poll_us = options.get("inbox_poll_us", 1750)
        self.instances.append(self)


@pytest.fixture
def worker(monkeypatch):
    import bscontroller

    Worker.instances = []
    monkeypatch.setattr(bscontroller, "RadioController", Worker)
    return Worker


@pytest.fixture
def capture(tmp_path):
    capture = EllisysCapture(tmp_path / "babblesim" / "ellisys.bttrp")
    yield capture
    capture.close()


@pytest.mark.parametrize("interval", [0, -1])
def test_controller_rejects_invalid_worker_interval(tmp_path, interval):
    with pytest.raises(ValueError, match="inbox_poll_us must be a positive integer"):
        _controller(tmp_path, inbox_poll_us=interval)


async def test_controller_hands_its_settings_and_captures_to_its_worker(
    tmp_path, worker, capture
):
    ctl = _controller(tmp_path, public_address="c0:ff:ee:00:00:01", inbox_poll_us=250)
    start = datetime.fromisoformat("2026-12-12T09:30:00+08:00")

    instance = ctl.create_worker(capture, wall_clock_start=start)

    assert instance is worker.instances[0]
    assert instance.name == "hci0"
    assert instance.address == "C0:FF:EE:00:00:01"
    assert instance.inbox_poll_us == 250
    assert (
        instance.options["hci_snoop_file"] == tmp_path / "bscontroller" / "hci0.snoop"
    )
    assert instance.options["rf_pcap_file"] == (
        tmp_path / "bscontroller" / "radio0.pcapng"
    )
    assert instance.options["ellisys_capture"] is capture
    assert instance.options["wall_clock_start"] == start
    with pytest.raises(RuntimeError, match="already has a worker"):
        ctl.create_worker(capture)
    ctl.release_worker()
    with pytest.raises(RuntimeError, match="not started"):
        await ctl.host_port()


async def test_controller_has_a_default_address_and_no_host_port_before_start(tmp_path):
    ctl = _controller(tmp_path)
    assert ctl.address == "F0:F1:F2:00:00:00"
    with pytest.raises(RuntimeError, match="not started"):
        await ctl.host_port()


def test_controller_preserves_worker_defaults(tmp_path, worker, capture):
    _controller(tmp_path).create_worker(capture)

    assert "inbox_poll_us" not in worker.instances[0].options
    assert worker.instances[0].inbox_poll_us == 1750
    assert worker.instances[0].options["config"] is None


def test_controllers_have_distinct_default_addresses(tmp_path, worker, capture):
    simulation = PhySimulation("sim", log_dir=tmp_path)
    for _ in range(2):
        _controller(tmp_path, simulation=simulation).create_worker(capture)

    assert len({instance.address for instance in worker.instances}) == 2


def test_controller_passes_its_config_to_the_worker(tmp_path, worker, capture):
    """Each Controller's ``ControllerConfig`` reaches its own worker unchanged."""
    from bscontroller import ControllerConfig

    first = ControllerConfig(max_connections=1)
    second = ControllerConfig(advertising_set_count=2)
    simulation = PhySimulation("sim", log_dir=tmp_path)
    for config in (first, second):
        _controller(tmp_path, simulation=simulation, config=config).create_worker(
            capture
        )

    assert [i.options["config"] for i in worker.instances] == [first, second]


@pytest.mark.parametrize(
    "config",
    [{"controllers": {"hci0": {"maxConnections": 1}}}, "controllers.json"],
    ids=["mapping", "path"],
)
def test_controller_requires_a_controller_config(tmp_path, config):
    """Only a ``ControllerConfig`` is accepted as ``config``."""
    with pytest.raises(TypeError, match="ControllerConfig"):
        _controller(tmp_path, config=config)
