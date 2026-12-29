# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Native BabbleSim integration tests for interference process registration."""

from __future__ import annotations

import os
import time
import uuid

import pytest

from bs2g4phy import PhySimulation, find_phy
from bs2g4phy.interference import (
    PlaybackInterference,
    WlanInterference,
    interference_binary,
)


def _require_interference_binary(source) -> None:
    binary = interference_binary(source, find_phy().parent)
    if not (binary.is_file() and os.access(binary, os.X_OK)):
        pytest.skip(f'BabbleSim interference binary not built: {binary.name}')


def test_wlan_short_window_synchronizes_and_advances(tmp_path) -> None:
    source = WlanInterference(channel=6, windows=[(1, 8000)])
    _require_interference_binary(source)
    sim = PhySimulation(f'phy_wlan_{uuid.uuid4().hex[:8]}', log_dir=tmp_path)
    endpoint = sim.add_device()
    sim.add_interference(source)

    started = time.monotonic()
    with sim:
        conn = endpoint.connection(blocking=True)
        conn.connect()
        try:
            sim.synchronize()
            conn.wait_sync(0)
            conn.wait_sync(12_000)
        finally:
            conn.close()
    assert time.monotonic() - started < 5.0


def test_playback_missing_input_fails_fast_during_synchronize(tmp_path) -> None:
    source = PlaybackInterference(tmp_path / 'does_not_exist')
    _require_interference_binary(source)
    sim = PhySimulation(f'phy_pb_{uuid.uuid4().hex[:8]}', log_dir=tmp_path)
    endpoint = sim.add_device()
    sim.add_interference(source)

    started = time.monotonic()
    with pytest.raises(
        RuntimeError, match=r'interference device 1 exited with status .*interf_1\.log'
    ):
        with sim:
            conn = endpoint.connection(blocking=True)
            conn.connect()
            try:
                sim.synchronize()
            finally:
                conn.close()
    assert time.monotonic() - started < 5.0
