# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The BabbleSim clock's contract with its PHY connection, without a PHY."""

import os
import select
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs2g4phy import NEVER, PhyConnection
from bs2g4phy.protocol import HEADER, TIME, WAIT, WAIT_END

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


def test_advance_to_us_rejects_non_int_before_io_and_preserves_large_ints(tmp_path):
    read_req, write_req = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    read_rsp, write_rsp = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    conn = PhyConnection(tmp_path, 0)
    conn.read_fd, conn.write_fd = read_rsp, write_req
    clock = BabbleSimClock(SimpleNamespace(dev_id=0, connection=lambda: conn))
    try:
        for invalid in (True, False, 1.0, '10'):
            with pytest.raises(TypeError, match='integer'):
                clock.advance_to_us(invalid)  # type: ignore[arg-type]
        assert clock.now_us == 0
        assert not select.select([read_req], [], [], 0)[0]

        for target in (10, (1 << 53) + 1):
            os.write(write_rsp, HEADER.pack(WAIT_END))
            assert clock.advance_to_us(target) == target
            assert clock.now_us == target
            assert os.read(read_req, HEADER.size + TIME.size) == (
                HEADER.pack(WAIT) + TIME.pack(target)
            )
    finally:
        conn.close()
        for fd in (read_req, write_req, read_rsp, write_rsp):
            os.close(fd)
