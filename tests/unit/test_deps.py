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
"""Readiness checks for artifacts built outside pytest."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bsworld import deps
from bsworld.interference import (
    BurstInterference,
    PlaybackInterference,
    WlanInterference,
)


def _build_outputs(build_dir, channel):
    binary = build_dir / "bin" / "bs_2G4_phy_v1"
    binary.parent.mkdir()
    binary.touch(mode=0o755)
    libraries = build_dir / "lib"
    libraries.mkdir()
    for name in ("lib_2G4Modem_BLE_simple.so", f"lib_2G4Channel_{channel}.so"):
        (libraries / name).touch()


def test_babblesim_check_accepts_basic_phy_without_interference_outputs(
    tmp_path,
) -> None:
    _build_outputs(tmp_path, "NtNcable")

    deps.check_babblesim_ready(SimpleNamespace(bsim_dir=tmp_path))


@pytest.mark.parametrize(
    "source, binary",
    [
        (BurstInterference(2402), "bs_device_2G4_burst_interf"),
        (WlanInterference(channel=6), "bs_device_2G4_WLAN_actmod"),
        (PlaybackInterference("capture"), "bs_device_2G4_playbackv2"),
    ],
)
def test_babblesim_check_requires_only_the_selected_interference_model(
    tmp_path, source, binary
) -> None:
    _build_outputs(tmp_path, "multiatt")
    env = SimpleNamespace(bsim_dir=tmp_path)
    path = tmp_path / "bin" / binary
    options = {"use_attenuation": True, "interference_sources": [source]}

    with pytest.raises(deps.BSWorldSetupError, match=binary):
        deps.check_babblesim_ready(env, **options)

    path.touch(mode=0o755)
    deps.check_babblesim_ready(env, **options)


def test_babblesim_check_rejects_unset_path() -> None:
    with pytest.raises(deps.BSWorldSetupError, match="BSIM_OUT_PATH"):
        deps.check_babblesim_ready(SimpleNamespace(bsim_dir=None))


def test_setup_errors_are_ordinary_failures_not_interpreter_exits() -> None:
    # A SystemExit raised inside a test is recorded as a plain failure, so the
    # readiness checks use an exception pytest can report and tests can assert.
    assert issubclass(deps.BSWorldSetupError, RuntimeError)
    assert not issubclass(deps.BSWorldSetupError, SystemExit)
