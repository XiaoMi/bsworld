# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Numeric validation shared by radio environment models."""

import math
from numbers import Real


def _finite_real(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _integer_time_us(name: str, value: object) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"{name} must be >= 0 us")
        return value
    time_us = _finite_real(name, value)
    if time_us < 0:
        raise ValueError(f"{name} must be >= 0 us")
    if not time_us.is_integer():
        raise ValueError(f"{name} must be an integer number of microseconds")
    return int(time_us)
