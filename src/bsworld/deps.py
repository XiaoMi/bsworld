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
"""Validate BabbleSim build outputs before spawning a simulation."""

from __future__ import annotations

from collections.abc import Iterable

from bs2g4phy import missing_outputs, phy_binary
from bs2g4phy.interference import InterferenceSource, interference_binary

from .env import Env


class BSWorldSetupError(RuntimeError):
    """A required artifact is missing or not configured.

    Raised before a topology starts, so pytest reports it as an ordinary
    failure against the test that needed the artifact.
    """


def check_babblesim_ready(
    env: Env,
    *,
    use_attenuation: bool = False,
    interference_sources: Iterable[InterferenceSource] = (),
) -> None:
    """Validate the selected BabbleSim runtime outputs."""
    if env.bsim_dir is None:
        raise BSWorldSetupError(
            (
                "Set BSIM_OUT_PATH to the BabbleSim output directory containing bin/ "
                "and lib/. See README.md."
            )
        )
    build_dir = env.bsim_dir
    channel = "multiatt" if use_attenuation else "NtNcable"
    required = [
        phy_binary(build_dir).relative_to(build_dir).as_posix(),
        "lib/lib_2G4Modem_BLE_simple.so",
        f"lib/lib_2G4Channel_{channel}.so",
    ]
    required.extend(
        dict.fromkeys(
            interference_binary(source, build_dir / "bin")
            .relative_to(build_dir)
            .as_posix()
            for source in interference_sources
        )
    )
    missing = missing_outputs(build_dir, required)
    if missing:
        raise BSWorldSetupError(
            "BabbleSim build outputs are missing.\nMissing:\n    "
            + "\n    ".join(missing)
            + "\nFollow the repo-based BabbleSim setup in README.md#build-and-test, "
            "then set BSIM_OUT_PATH to the build output directory "
            f"containing bin/ and lib/ (currently {env.bsim_dir})."
        )


__all__ = [
    "BSWorldSetupError",
    "check_babblesim_ready",
]
