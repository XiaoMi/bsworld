# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Integer microsecond scheduling."""

from ._loop import DEFAULT_MAX_IDLE_STEP_US, SimulationEventLoop, SimulationTimer

__all__ = ['DEFAULT_MAX_IDLE_STEP_US', 'SimulationEventLoop', 'SimulationTimer']
