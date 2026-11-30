# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Python interface to the BabbleSim 2.4 GHz PHY."""

from .channel import (
    ChannelAttenuation,
    StaticAttenuation,
    TimedAttenuation,
    write_attenuation_matrix,
)
from .clock import BabbleSimClock
from .device import (
    PhyConnection,
    PhyEndpoint,
    PhyRequestGate,
    frequency_offset,
    simulation_directory,
    simulation_root,
)
from .process import (
    PhyProcess,
    device_lock_paths,
    find_phy,
    missing_outputs,
    phy_binary,
    phy_command,
    phy_ready_path,
    simulation_results_directory,
)
from .protocol import (
    BSIM_CONNECT_TIMEOUT_SECONDS,
    BSIM_IO_TIMEOUT_SECONDS,
    NEVER,
    Modulation,
    RxStatus,
)
from .simulation import PhySimulation

__all__ = [
    'BSIM_CONNECT_TIMEOUT_SECONDS',
    'BSIM_IO_TIMEOUT_SECONDS',
    'BabbleSimClock',
    'ChannelAttenuation',
    'Modulation',
    'NEVER',
    'PhyConnection',
    'PhyEndpoint',
    'PhyProcess',
    'PhyRequestGate',
    'PhySimulation',
    'RxStatus',
    'StaticAttenuation',
    'TimedAttenuation',
    'device_lock_paths',
    'find_phy',
    'frequency_offset',
    'missing_outputs',
    'phy_binary',
    'phy_command',
    'phy_ready_path',
    'simulation_directory',
    'simulation_results_directory',
    'simulation_root',
    'write_attenuation_matrix',
]
