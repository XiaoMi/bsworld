# Copyright 2026 Xiaomi Corporation
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Validate directed attenuation models and serialization."""

from __future__ import annotations

from pathlib import Path

import pytest

from bs2g4phy.channel import (
    ChannelAttenuation,
    StaticAttenuation,
    TimedAttenuation,
    write_attenuation_matrix,
)


def test_timed_attenuation_requires_matching_lengths() -> None:
    with pytest.raises(ValueError, match="same length"):
        TimedAttenuation(tx=0, rx=1, times_us=[0, 10], attenuation_db=[40.0])


def test_timed_attenuation_requires_at_least_two_points() -> None:
    with pytest.raises(ValueError, match="at least 2 time points"):
        TimedAttenuation(tx=0, rx=1, times_us=[0], attenuation_db=[40.0])


def test_timed_attenuation_requires_strictly_ascending_times() -> None:
    with pytest.raises(ValueError, match="strictly ascending"):
        TimedAttenuation(
            tx=0, rx=1, times_us=[0, 10, 10], attenuation_db=[1.0, 2.0, 3.0]
        )


def test_timed_attenuation_accepts_valid_points() -> None:
    tp = TimedAttenuation(
        tx=0, rx=1, times_us=[0, 10, 20], attenuation_db=[40.0, 60.0, 50.0]
    )
    assert tp.times_us == [0, 10, 20]


@pytest.mark.parametrize("times_us", [[0.5, 10], [-1, 10]])
def test_timed_attenuation_rejects_invalid_times(times_us) -> None:
    with pytest.raises(ValueError, match="times_us"):
        TimedAttenuation(tx=0, rx=1, times_us=times_us, attenuation_db=[40.0, 60.0])


def test_timed_attenuation_rejects_non_finite_attenuation() -> None:
    with pytest.raises(ValueError, match="attenuation_db"):
        TimedAttenuation(
            tx=0, rx=1, times_us=[0, 10], attenuation_db=[40.0, float("nan")]
        )


def test_channel_attenuation_rejects_matrix_file_with_generated_paths() -> None:
    with pytest.raises(ValueError, match="either matrix_file or generated paths"):
        ChannelAttenuation(
            matrix_file=Path("matrix.txt"),
            static_paths=[StaticAttenuation(tx=0, rx=1, attenuation_db=50.0)],
        )


def test_channel_attenuation_allows_matrix_file_alone() -> None:
    ca = ChannelAttenuation(matrix_file=Path("matrix.txt"))
    assert ca.matrix_file == Path("matrix.txt")


def test_channel_attenuation_defaults() -> None:
    ca = ChannelAttenuation()
    assert ca.default_attenuation_db == 60.0
    assert ca.static_paths == []
    assert ca.timed_paths == []


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"default_attenuation_db": -101.0}, "default_attenuation_db"),
        ({"default_attenuation_db": 101.0}, "default_attenuation_db"),
        ({"extra_attenuation_db": -101.0}, "extra_attenuation_db"),
        ({"extra_attenuation_db": 101.0}, "extra_attenuation_db"),
    ],
)
def test_channel_attenuation_rejects_bsim_cli_out_of_range(kwargs, field) -> None:
    with pytest.raises(ValueError, match=field):
        ChannelAttenuation(**kwargs)


def test_static_attenuation_rejects_non_finite_value() -> None:
    with pytest.raises(ValueError, match="attenuation_db"):
        StaticAttenuation(tx=0, rx=1, attenuation_db=float("nan"))


@pytest.mark.parametrize("relative", [False, True])
def test_write_attenuation_matrix_accepts_typed_paths(
    tmp_path, monkeypatch, relative
) -> None:
    monkeypatch.chdir(tmp_path)
    out_dir = Path("attenuation") if relative else tmp_path / "attenuation"
    matrix = write_attenuation_matrix(
        out_dir,
        static_paths=[StaticAttenuation(tx=0, rx=1, attenuation_db=50.0)],
        timed_paths=[
            TimedAttenuation(tx=1, rx=0, times_us=[0, 10], attenuation_db=[40.0, 60.0])
        ],
    )

    curve = tmp_path / "attenuation" / "timed_att_1_0_0.txt"
    assert matrix.read_text() == f'0 1 : 50.0\n1 0 : "{curve}"\n'
    assert curve.read_text() == "0    40.0\n10    60.0\n"


def test_timed_attenuation_preserves_large_ints_and_isolates_caller_lists():
    large = (1 << 53) + 1
    times = [0, 10.0, large]
    attenuation = [40.0, 50.0, 60.0]

    path = TimedAttenuation(0, 1, times, attenuation)
    assert path.times_us == [0, 10, large]
    assert times == [0, 10.0, large]

    times.append(large + 1)
    attenuation.clear()
    assert path.times_us == [0, 10, large]
    assert path.attenuation_db == [40.0, 50.0, 60.0]

    bad_times = [0.0, -1]
    with pytest.raises(ValueError, match=">= 0 us"):
        TimedAttenuation(0, 1, bad_times, [40.0, 60.0])
    assert bad_times == [0.0, -1]
    assert type(bad_times[0]) is float
