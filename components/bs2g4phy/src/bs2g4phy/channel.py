# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Directed path attenuation and matrix serialization for the multiatt model."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Generic, TypeVar

from ._validation import _finite_real, _integer_time_us

_Endpoint = TypeVar('_Endpoint')
_BSIM_CHANNEL_ATTENUATION_MIN_DB: Final = -100.0
_BSIM_CHANNEL_ATTENUATION_MAX_DB: Final = 100.0


def _validate_channel_attenuation(name: str, value: object) -> None:
    attenuation = _finite_real(name, value)
    if not (
        _BSIM_CHANNEL_ATTENUATION_MIN_DB
        <= attenuation
        <= _BSIM_CHANNEL_ATTENUATION_MAX_DB
    ):
        raise ValueError(
            f"{name} must be between {_BSIM_CHANNEL_ATTENUATION_MIN_DB} and "
            f"{_BSIM_CHANNEL_ATTENUATION_MAX_DB} dB"
        )


@dataclass
class TimedAttenuation(Generic[_Endpoint]):
    """Per-path time-varying attenuation for lib_2G4Channel_multiatt.

    Describes how the attenuation between a specific (tx, rx) device pair
    changes over simulation time. The PHY linearly interpolates between
    consecutive (time, attenuation) points.

    tx / rx: device IDs or endpoint references supplied by the caller.
    times_us: simulation timestamps in microseconds, strictly ascending.
    attenuation_db: attenuation value at the corresponding timestamp.
    """

    tx: _Endpoint
    rx: _Endpoint
    times_us: list[int]
    attenuation_db: list[float]

    def __post_init__(self) -> None:
        if len(self.times_us) != len(self.attenuation_db):
            raise ValueError(
                (
                    "TimedAttenuation: times_us and attenuation_db must have the same "
                    "length"
                )
            )
        if len(self.times_us) < 2:
            raise ValueError("TimedAttenuation: at least 2 time points required")
        for index, time_us in enumerate(self.times_us):
            self.times_us[index] = _integer_time_us(
                f"TimedAttenuation.times_us[{index}]", time_us
            )
        if any(b <= a for a, b in zip(self.times_us, self.times_us[1:])):
            raise ValueError("TimedAttenuation: times_us must be strictly ascending")
        for index, attenuation_db in enumerate(self.attenuation_db):
            _finite_real(f"TimedAttenuation.attenuation_db[{index}]", attenuation_db)


@dataclass
class StaticAttenuation(Generic[_Endpoint]):
    """Fixed per-path attenuation for lib_2G4Channel_multiatt.

    tx / rx: device IDs or endpoint references supplied by the caller.
    attenuation_db: fixed attenuation for that directed path.
    """

    tx: _Endpoint
    rx: _Endpoint
    attenuation_db: float

    def __post_init__(self) -> None:
        _finite_real("StaticAttenuation.attenuation_db", self.attenuation_db)


@dataclass
class ChannelAttenuation(Generic[_Endpoint]):
    """PHY channel attenuation model (lib_2G4Channel_multiatt).

    default_attenuation_db: applied to all NxN device pairs not covered by
        timed_paths or matrix_file.
    extra_attenuation_db: additional attenuation stacked on top of every path.
    matrix_file: path to a static NxN attenuation matrix file. Mutually
        exclusive with static_paths and timed_paths (use one mode or the other).
    static_paths: fixed per-path attenuation profiles.
    timed_paths: time-varying per-path attenuation profiles.
    """

    default_attenuation_db: float = 60.0
    extra_attenuation_db: float = 0.0
    matrix_file: Path | None = None
    static_paths: list[StaticAttenuation[_Endpoint]] = field(default_factory=list)
    timed_paths: list[TimedAttenuation[_Endpoint]] = field(default_factory=list)

    def __post_init__(self) -> None:
        _validate_channel_attenuation(
            "ChannelAttenuation.default_attenuation_db", self.default_attenuation_db
        )
        _validate_channel_attenuation(
            "ChannelAttenuation.extra_attenuation_db", self.extra_attenuation_db
        )
        if self.matrix_file is not None and (self.static_paths or self.timed_paths):
            raise ValueError(
                (
                    "ChannelAttenuation: use either matrix_file or generated paths, "
                    "not both"
                )
            )


def write_attenuation_matrix(
    out_dir: Path,
    *,
    static_paths: Iterable[StaticAttenuation[int] | tuple[int, int, float]],
    timed_paths: Iterable[
        TimedAttenuation[int] | tuple[int, int, list[int], list[float]]
    ],
) -> Path:
    """Serialize directed paths whose endpoints are resolved PHY device IDs."""
    lines = []
    for path in static_paths:
        tx, rx, db = (
            (path.tx, path.rx, path.attenuation_db)
            if isinstance(path, StaticAttenuation)
            else path
        )
        lines.append(f'{tx} {rx} : {db}')
    out_dir.mkdir(parents=True, exist_ok=True)
    for index, path in enumerate(timed_paths):
        tx, rx, times, levels = (
            (path.tx, path.rx, path.times_us, path.attenuation_db)
            if isinstance(path, TimedAttenuation)
            else path
        )
        curve = out_dir / f'timed_att_{tx}_{rx}_{index}.txt'
        with curve.open('w') as output:
            for at_us, db in zip(times, levels, strict=True):
                output.write(f'{at_us}    {db}\n')
        # The native PHY reads these paths from its own working directory.
        lines.append(f'{tx} {rx} : "{curve.resolve()}"')
    matrix = out_dir / 'att_matrix.txt'
    matrix.write_text('\n'.join(lines) + '\n')
    return matrix


__all__ = [
    'ChannelAttenuation',
    'StaticAttenuation',
    'TimedAttenuation',
    'write_attenuation_matrix',
]
