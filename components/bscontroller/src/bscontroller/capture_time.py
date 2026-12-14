# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Convert a wall-clock start for BTSnoop and PCAPNG captures."""

from datetime import datetime, timedelta, timezone

UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND = timedelta(microseconds=1)


def capture_start_us(start: datetime) -> int:
    """Convert an aware datetime to nonnegative Unix microseconds."""
    if start.utcoffset() is None:
        raise ValueError('wall-clock start needs a UTC offset, such as +08:00')
    offset_us = (start - UNIX_EPOCH) // _MICROSECOND
    if offset_us < 0:
        raise ValueError('wall-clock start is before the Unix epoch')
    return offset_us
