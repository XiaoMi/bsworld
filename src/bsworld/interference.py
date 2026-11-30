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
"""Interference sources and directed attenuation paths for a test topology."""

from __future__ import annotations

from dataclasses import dataclass

from bs2g4phy import ChannelAttenuation, StaticAttenuation, TimedAttenuation
from bs2g4phy.interference import (
    BSIM_INTERFERENCE_MAX_WINDOWS,
    SUPPORTED_INTERF_TYPES,
    SUPPORTED_WLAN_CONFIG_SETS,
    BurstInterference,
    InterferenceSource,
    InterfType,
    PlaybackInterference,
    WlanConfigSet,
    WlanInterference,
)

from .devices import BSController


@dataclass(frozen=True, eq=False)
class InterferenceRef:
    """Stable reference to an interference source registered on a topology."""

    index: int


PathEndpoint = int | BSController | InterferenceRef


__all__ = [
    "InterfType",
    "PathEndpoint",
    "WlanConfigSet",
    "SUPPORTED_INTERF_TYPES",
    "SUPPORTED_WLAN_CONFIG_SETS",
    "BSIM_INTERFERENCE_MAX_WINDOWS",
    "BurstInterference",
    "WlanInterference",
    "PlaybackInterference",
    "ChannelAttenuation",
    "InterferenceRef",
    "StaticAttenuation",
    "TimedAttenuation",
    "InterferenceSource",
]
