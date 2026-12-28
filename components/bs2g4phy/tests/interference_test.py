# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Validation and launch arguments for BabbleSim interference models."""

from pathlib import Path

import pytest

from bs2g4phy.interference import (
    BSIM_INTERFERENCE_MAX_WINDOWS,
    BurstInterference,
    PlaybackInterference,
    WlanInterference,
    interference_command,
)


def test_wlan_requires_channel_or_freq() -> None:
    with pytest.raises(ValueError, match="either channel or center_freq_mhz"):
        WlanInterference()


def test_wlan_rejects_both_channel_and_freq() -> None:
    with pytest.raises(ValueError, match="not both"):
        WlanInterference(channel=6, center_freq_mhz=2437.0)


def test_wlan_accepts_channel_only() -> None:
    src = WlanInterference(channel=14)
    assert src.channel == 14
    assert src.center_freq_mhz is None


def test_wlan_accepts_freq_only() -> None:
    src = WlanInterference(center_freq_mhz=2437.0)
    assert src.center_freq_mhz == 2437.0


@pytest.mark.parametrize("channel", [0, 15, 6.5, True])
def test_wlan_rejects_invalid_channel(channel) -> None:
    with pytest.raises(ValueError, match="channel"):
        WlanInterference(channel=channel)


def test_wlan_accepts_extended_config_set() -> None:
    src = WlanInterference(channel=6, config_set="50_24M")
    assert src.config_set == "50_24M"


@pytest.mark.parametrize("config_set", ["", "Browser", "50_11M"])
def test_wlan_rejects_unknown_config_set(config_set) -> None:
    with pytest.raises(ValueError, match="config_set"):
        WlanInterference(channel=6, config_set=config_set)


@pytest.mark.parametrize("mod_type", ["", "WN3", "Prop2M"])
def test_wlan_rejects_unsupported_mod_type(mod_type) -> None:
    with pytest.raises(ValueError, match="mod_type"):
        WlanInterference(channel=6, mod_type=mod_type)


def test_burst_interference_defaults() -> None:
    burst = BurstInterference(center_freq_mhz=2402.0)
    assert burst.power_dbm == 20.0
    assert burst.interf_type == "CW"
    assert burst.windows == []


@pytest.mark.parametrize("center_freq_mhz", [2273.0, 2527.0, 2402.5])
def test_burst_interference_frequency_range(center_freq_mhz) -> None:
    if center_freq_mhz == 2402.5:
        assert (
            BurstInterference(center_freq_mhz=center_freq_mhz).center_freq_mhz
            == center_freq_mhz
        )
    else:
        with pytest.raises(ValueError, match="center_freq_mhz"):
            BurstInterference(center_freq_mhz=center_freq_mhz)


@pytest.mark.parametrize("power_dbm", [-129.0, 128.0, float("inf")])
def test_burst_interference_rejects_invalid_power(power_dbm) -> None:
    with pytest.raises(ValueError, match="power_dbm"):
        BurstInterference(center_freq_mhz=2402.0, power_dbm=power_dbm)


@pytest.mark.parametrize("interf_type", ["", "WN3", "BLI", "Prop2M"])
def test_burst_interference_rejects_unsupported_type(interf_type) -> None:
    with pytest.raises(ValueError, match="interf_type"):
        BurstInterference(center_freq_mhz=2402.0, interf_type=interf_type)


@pytest.mark.parametrize(
    "windows",
    [
        [(0, 1)],
        [(1, 1)],
        [(1, 3), (3, 4)],
        [(1, 3), (2, 4)],
        [(1.5, 3)],
    ],
)
def test_burst_interference_rejects_invalid_windows(windows) -> None:
    with pytest.raises(ValueError, match="windows"):
        BurstInterference(center_freq_mhz=2402.0, windows=windows)


def test_burst_interference_rejects_too_many_windows() -> None:
    windows = [(i * 2 + 1, i * 2 + 2) for i in range(BSIM_INTERFERENCE_MAX_WINDOWS + 1)]
    with pytest.raises(ValueError, match="at most"):
        BurstInterference(center_freq_mhz=2402.0, windows=windows)


def test_burst_interference_rejects_invalid_random_seed() -> None:
    with pytest.raises(ValueError, match="rand_seed"):
        BurstInterference(center_freq_mhz=2402.0, rand_seed=-1)


def test_playback_interference_defaults_enable_all_streams() -> None:
    pb = PlaybackInterference(input_file=Path("cap"))
    assert (pb.tx, pb.rx, pb.rssi, pb.cca) == (True, True, True, True)


def test_interference_argv_builders_cover_burst_wlan_and_playback(tmp_path) -> None:
    bin_dir = tmp_path / "bin"

    burst = interference_command(
        BurstInterference(
            2402.0, power_dbm=5, interf_type="CW", windows=[(1, 2)], rand_seed=7
        ),
        sim_id="sim",
        dev_id=3,
        bin_dir=bin_dir,
    )
    wlan = interference_command(
        WlanInterference(channel=6, config_set="VideoConf", rand_seed=9),
        sim_id="sim",
        dev_id=4,
        bin_dir=bin_dir,
    )
    playback = interference_command(
        PlaybackInterference(input_file=Path("capture"), rx=False, cca=False),
        sim_id="sim",
        dev_id=5,
        bin_dir=bin_dir,
    )

    assert burst == [
        bin_dir / "bs_device_2G4_burst_interf",
        "-s=sim",
        "-d=3",
        "-centerfreq=2402.0",
        "-power=5",
        "-type=CW",
        "-rs=7",
        "-timestart",
        "1",
        "-timeend",
        "2",
    ]
    assert "-channel=6" in wlan
    assert "-ConfigSet=VideoConf" in wlan
    assert "-rs=9" in wlan
    assert playback[-2:] == ["-rxoff", "-ccaoff"]


def test_interference_windows_preserve_large_ints_and_isolate_caller_list():
    start = (1 << 53) + 1
    end = start + 1
    windows = [(start, end)]

    burst = BurstInterference(center_freq_mhz=2402.0, windows=windows)
    windows.clear()
    assert burst.windows == [(start, end)]

    with pytest.raises(ValueError, match="finite number"):
        BurstInterference(center_freq_mhz=2402.0, windows=[(True, 10)])
