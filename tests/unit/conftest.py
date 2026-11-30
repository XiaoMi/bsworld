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
"""Shared fixtures for isolated BSWorld unit tests."""

from pathlib import Path

import pytest
from tests.unit.helpers import SpawnRecorder, make_env

from bsworld.env import Env


@pytest.fixture(autouse=True)
def isolated_phy_state(tmp_path, monkeypatch):
    monkeypatch.setattr("bs2g4phy.device.simulation_root", lambda: tmp_path / "state")


@pytest.fixture
def unit_env(tmp_path: Path) -> Env:
    return make_env(tmp_path)


@pytest.fixture
def spawn_recorder() -> SpawnRecorder:
    return SpawnRecorder()
