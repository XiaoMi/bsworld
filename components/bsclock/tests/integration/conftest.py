# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Asyncio loops on the time of a real BabbleSim PHY.

They skip without a BabbleSim build in ``BSIM_OUT_PATH``.
"""

import bs2g4phy
import pytest


@pytest.fixture(autouse=True)
def _babblesim_build() -> None:
    try:
        binary = bs2g4phy.find_phy()
    except ValueError as error:
        pytest.skip(f'needs a BabbleSim build: {error}')
    missing = bs2g4phy.missing_outputs(
        binary.parent.parent,
        ('lib/lib_2G4Modem_BLE_simple.so', 'lib/lib_2G4Channel_NtNcable.so'),
    )
    if missing:
        pytest.skip(f'needs BabbleSim build outputs: {", ".join(missing)}')
