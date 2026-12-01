# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BabbleSim interference devices and their launch options."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal, get_args

from ._validation import _finite_real, _integer_time_us

InterfType = Literal[
    'CW',
    'WLAN',
    'BLE',
    'WN1',
    'WN2',
    'WN4',
    'WN8',
    'WN16',
    'WN20',
    'WN40',
    'WN80',
]

WlanConfigSet = Literal[
    'VoIP',
    'VideoConf',
    'FileDownload',
    'FileDownload_24M',
    'FileDownload_12M',
    'FileDownload_6M',
    '100',
    '100_24M',
    '100_12M',
    '100_6M',
    '50',
    '50_24M',
    '50_12M',
    '50_6M',
    '25',
    '25_24M',
    '25_12M',
    '25_6M',
    '10',
    '10_24M',
    '10_12M',
    '10_6M',
    '5',
]

# Derived from the annotations above so the accepted values are declared once.
SUPPORTED_INTERF_TYPES: Final[tuple[str, ...]] = get_args(InterfType)
SUPPORTED_WLAN_CONFIG_SETS: Final[tuple[str, ...]] = get_args(WlanConfigSet)
BSIM_CENTER_FREQ_MIN_MHZ: Final = 2273.0
BSIM_CENTER_FREQ_MAX_MHZ: Final = 2527.0
BSIM_POWER_MIN_DBM: Final = -128.0
BSIM_POWER_MAX_DBM: Final = 127.0
BSIM_INTERFERENCE_MAX_WINDOWS: Final = 256
BSIM_WLAN_CHANNEL_MIN: Final = 1
BSIM_WLAN_CHANNEL_MAX: Final = 14
BSIM_RANDOM_SEED_MAX: Final = 0xFFFFFFFF


def _validate_center_freq_mhz(name: str, value: object) -> None:
    freq = _finite_real(name, value)
    if not (BSIM_CENTER_FREQ_MIN_MHZ < freq < BSIM_CENTER_FREQ_MAX_MHZ):
        raise ValueError(
            f'{name} must be > {BSIM_CENTER_FREQ_MIN_MHZ} and < '
            f'{BSIM_CENTER_FREQ_MAX_MHZ} MHz'
        )


def _validate_power_dbm(name: str, value: object) -> None:
    power = _finite_real(name, value)
    if not (BSIM_POWER_MIN_DBM <= power <= BSIM_POWER_MAX_DBM):
        raise ValueError(
            f'{name} must be between {BSIM_POWER_MIN_DBM} and {BSIM_POWER_MAX_DBM} dBm'
        )


def _validate_choice(name: str, value: str, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        choices = ', '.join(allowed)
        raise ValueError(f'{name} must be one of: {choices}')


def _validate_random_seed(name: str, value: int | None) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{name} must be an unsigned 32-bit integer')
    if not (0 <= value <= BSIM_RANDOM_SEED_MAX):
        raise ValueError(f'{name} must be between 0 and {BSIM_RANDOM_SEED_MAX}')


def _validate_windows(
    name: str, windows: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    if len(windows) > BSIM_INTERFERENCE_MAX_WINDOWS:
        raise ValueError(
            f'{name} supports at most {BSIM_INTERFERENCE_MAX_WINDOWS} windows'
        )

    normalized: list[tuple[int, int]] = []
    previous_end = 0
    for index, window in enumerate(windows):
        try:
            start_raw, end_raw = window
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f'{name}[{index}] must be a (start_us, end_us) pair'
            ) from exc
        start = _integer_time_us(f'{name}[{index}].start_us', start_raw)
        end = _integer_time_us(f'{name}[{index}].end_us', end_raw)
        if start <= 0:
            raise ValueError(f'{name}[{index}].start_us must be > 0 us')
        if end <= start:
            raise ValueError(f'{name}[{index}].end_us must be greater than start_us')
        if start <= previous_end:
            raise ValueError(f'{name} must be strictly ordered and non-overlapping')
        normalized.append((start, end))
        previous_end = end
    return normalized


@dataclass
class BurstInterference:
    """Burst interferer: fixed-frequency, optionally gated by time windows.

    Maps to bs_device_2G4_burst_interf.
    windows: list of (start_us, end_us) pairs; empty = run for entire simulation.
    """

    center_freq_mhz: float
    power_dbm: float = 20.0
    interf_type: InterfType = 'CW'
    windows: list[tuple[int, int]] = field(default_factory=list)
    rand_seed: int | None = None

    def __post_init__(self) -> None:
        _validate_center_freq_mhz(
            'BurstInterference.center_freq_mhz', self.center_freq_mhz
        )
        _validate_power_dbm('BurstInterference.power_dbm', self.power_dbm)
        _validate_choice(
            'BurstInterference.interf_type', self.interf_type, SUPPORTED_INTERF_TYPES
        )
        self.windows = _validate_windows('BurstInterference.windows', self.windows)
        _validate_random_seed('BurstInterference.rand_seed', self.rand_seed)


@dataclass
class WlanInterference:
    """WLAN activity model: realistic WiFi channel occupancy pattern.

    Maps to bs_device_2G4_WLAN_actmod.
    Specify either channel (1-14) or center_freq_mhz, not both.
    windows: list of (start_us, end_us) pairs; empty = run for entire simulation.
    """

    channel: int | None = None
    center_freq_mhz: float | None = None
    power_dbm: float = 20.0
    config_set: WlanConfigSet = '5'
    mod_type: InterfType = 'WLAN'
    windows: list[tuple[int, int]] = field(default_factory=list)
    rand_seed: int | None = None

    def __post_init__(self) -> None:
        if self.channel is None and self.center_freq_mhz is None:
            raise ValueError(
                'WlanInterference: specify either channel or center_freq_mhz'
            )
        if self.channel is not None and self.center_freq_mhz is not None:
            raise ValueError(
                'WlanInterference: specify either channel or center_freq_mhz, not both'
            )
        if self.channel is not None:
            if isinstance(self.channel, bool) or not isinstance(self.channel, int):
                raise ValueError('WlanInterference.channel must be an integer')
            if not (BSIM_WLAN_CHANNEL_MIN <= self.channel <= BSIM_WLAN_CHANNEL_MAX):
                raise ValueError(
                    f'WlanInterference.channel must be between {BSIM_WLAN_CHANNEL_MIN} '
                    f'and {BSIM_WLAN_CHANNEL_MAX}'
                )
        if self.center_freq_mhz is not None:
            _validate_center_freq_mhz(
                'WlanInterference.center_freq_mhz', self.center_freq_mhz
            )
        _validate_power_dbm('WlanInterference.power_dbm', self.power_dbm)
        _validate_choice(
            'WlanInterference.config_set', self.config_set, SUPPORTED_WLAN_CONFIG_SETS
        )
        _validate_choice(
            'WlanInterference.mod_type', self.mod_type, SUPPORTED_INTERF_TYPES
        )
        self.windows = _validate_windows('WlanInterference.windows', self.windows)
        _validate_random_seed('WlanInterference.rand_seed', self.rand_seed)


@dataclass
class PlaybackInterference:
    """Replay recorded interference from BabbleSim CSV dumps.

    Maps to bs_device_2G4_playbackv2.
    input_file: path prefix (without extension); expects .Txv2.csv / .Rxv2.csv /
    .RSSI.csv / .CCA.csv alongside.
    """

    input_file: Path
    tx: bool = True
    rx: bool = True
    rssi: bool = True
    cca: bool = True


InterferenceSource = BurstInterference | WlanInterference | PlaybackInterference


def interference_binary(src: InterferenceSource, bin_dir: Path) -> Path:
    """Locate the executable for the selected interference model."""
    for model, name in (
        (BurstInterference, 'bs_device_2G4_burst_interf'),
        (WlanInterference, 'bs_device_2G4_WLAN_actmod'),
        (PlaybackInterference, 'bs_device_2G4_playbackv2'),
    ):
        if isinstance(src, model):
            return bin_dir / name
    raise TypeError(f'unknown interference source type: {type(src)}')


def interference_command(
    src: InterferenceSource,
    *,
    sim_id: str,
    dev_id: int,
    bin_dir: Path,
) -> list[str | Path]:
    """Build the command line for `src` as device `dev_id` in `sim_id`.

    Use with `interference_binary()` to launch a source yourself; PhySimulation
    does this for sources registered with `add_interference()`.
    """
    argv: list[str | Path] = [
        interference_binary(src, bin_dir),
        f'-s={sim_id}',
        f'-d={dev_id}',
    ]

    if isinstance(src, BurstInterference):
        argv += [
            f'-centerfreq={src.center_freq_mhz}',
            f'-power={src.power_dbm}',
            f'-type={src.interf_type}',
        ]
        if src.rand_seed is not None:
            argv.append(f'-rs={src.rand_seed}')
        _append_windows(argv, src.windows)
        return argv

    if isinstance(src, WlanInterference):
        if src.channel is not None:
            argv.append(f'-channel={src.channel}')
        else:
            argv.append(f'-centerfreq={src.center_freq_mhz}')
        argv += [
            f'-power={src.power_dbm}',
            f'-mod={src.mod_type}',
            f'-ConfigSet={src.config_set}',
        ]
        if src.rand_seed is not None:
            argv.append(f'-rs={src.rand_seed}')
        _append_windows(argv, src.windows)
        return argv

    argv.append(f'-inputf={Path(src.input_file).resolve()}')
    if not src.tx:
        argv.append('-txoff')
    if not src.rx:
        argv.append('-rxoff')
    if not src.rssi:
        argv.append('-rssioff')
    if not src.cca:
        argv.append('-ccaoff')
    return argv


def _append_windows(argv: list[str | Path], windows: list[tuple[int, int]]) -> None:
    if not windows:
        return
    argv.append('-timestart')
    argv.extend(str(start) for start, _ in windows)
    argv.append('-timeend')
    argv.extend(str(end) for _, end in windows)


__all__ = [
    'BSIM_INTERFERENCE_MAX_WINDOWS',
    'SUPPORTED_INTERF_TYPES',
    'SUPPORTED_WLAN_CONFIG_SETS',
    'BurstInterference',
    'InterfType',
    'InterferenceSource',
    'PlaybackInterference',
    'WlanConfigSet',
    'WlanInterference',
    'interference_binary',
    'interference_command',
]
