# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Wall-clock start of the external Host sample's captures."""

from datetime import datetime

import pytest

from samples.serve import capture_wall_clock_start


def test_real_time_starts_at_local_time_by_default():
    before = datetime.now().astimezone()
    start = capture_wall_clock_start(realtime=True)
    after = datetime.now().astimezone()

    assert before <= start <= after
    assert start.utcoffset() == before.utcoffset()


def test_simulated_time_defaults_to_unix_epoch():
    start = capture_wall_clock_start(realtime=False)
    assert start.isoformat() == '1970-01-01T00:00:00+00:00'


@pytest.mark.parametrize('realtime', [False, True])
def test_explicit_start_time_wins_in_both_modes(realtime):
    start = capture_wall_clock_start(realtime, '2026-12-12T09:30:00+08:00')
    assert start.isoformat() == '2026-12-12T09:30:00+08:00'
