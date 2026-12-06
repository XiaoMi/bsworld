# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The BabbleSim clock's contract with its PHY connection, without a PHY."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs2g4phy import NEVER

from bsclock import BabbleSimClock


def test_clock_time_changes_only_after_each_grant():
    """Each target is a blocking WAIT; ``now_us`` changes once it is granted.

    Expected:
        - The first grant is at 0; ``now_us`` holds its old value during each
          WAIT and becomes the target after it.
        - Decreasing, NEVER and negative targets raise before any WAIT.
    """
    connection = Mock()
    clock = BabbleSimClock(
        SimpleNamespace(dev_id=3, connection=lambda: connection), step_timeout_seconds=7
    )
    waits = []
    connection.wait_sync.side_effect = lambda target_us, timeout: waits.append(
        (target_us, timeout, clock.now_us)
    )

    assert clock.dev_id == 3 and clock.now_us == 0
    clock.connect(timeout=2)
    connection.connect.assert_called_once_with(2)
    clock.synchronize()
    assert clock.advance_to_us(1_234) == clock.now_us == 1_234
    clock.synchronize()
    assert waits == [(0, 7, 0), (1_234, 7, 0), (1_234, 7, 1_234)]
    for invalid in (1_233, NEVER, -1):
        with pytest.raises(ValueError, match='nondecreasing'):
            clock.advance_to_us(invalid)
    assert len(waits) == 3
    clock.close()
    connection.close.assert_called_once()
