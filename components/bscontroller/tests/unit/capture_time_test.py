# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Unix timestamp of simulation time zero."""

from datetime import datetime

import pytest

from bscontroller.capture_time import capture_start_us


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('1970-01-01T00:00:00Z', 0),
        ('2026-12-12T09:30:00.000001+08:00', 1_797_039_000_000_001),
        ('1970-01-01T00:00:00-05:00', 5 * 3600 * 10**6),
    ],
)
def test_wall_clock_start_converts_to_unix_microseconds(value, expected):
    start = datetime.fromisoformat(value)

    assert capture_start_us(start) == expected


@pytest.mark.parametrize(
    ('value', 'reason'),
    [
        ('2026-12-12T09:30:00', 'UTC offset'),
        ('1969-12-31T23:59:59Z', 'before the Unix epoch'),
    ],
)
def test_wall_clock_start_rejects_invalid_dates(value, reason):
    with pytest.raises(ValueError, match=reason):
        capture_start_us(datetime.fromisoformat(value))
