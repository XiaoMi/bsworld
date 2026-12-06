# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests of the bs2g4phy API against a real BabbleSim PHY.

They skip without a BabbleSim build in ``BSIM_OUT_PATH``.
"""

import pytest

from bs2g4phy import find_phy, missing_outputs


@pytest.fixture(autouse=True)
def _babblesim_build() -> None:
    try:
        binary = find_phy()
    except ValueError as error:
        pytest.skip(f'needs a BabbleSim build: {error}')
    missing = missing_outputs(
        binary.parent.parent,
        (
            'lib/lib_2G4Modem_BLE_simple.so',
            'lib/lib_2G4Channel_NtNcable.so',
            'lib/lib_2G4Channel_multiatt.so',
        ),
    )
    if missing:
        pytest.skip(f'needs BabbleSim build outputs: {", ".join(missing)}')
