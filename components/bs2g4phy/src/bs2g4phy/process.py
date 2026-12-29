# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BabbleSim PHY executable discovery and process ownership."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from .channel import ChannelAttenuation, write_attenuation_matrix
from .device import device_lock_path, simulation_directory


def missing_outputs(directory: Path, required: Iterable[str]) -> list[str]:
    """Report missing outputs and non-executable entries under bin/."""
    return [
        str(directory / rel)
        for rel in required
        if not (directory / rel).is_file()
        or (rel.startswith('bin/') and not os.access(directory / rel, os.X_OK))
    ]


def phy_binary(directory: Path) -> Path:
    """Return the expected PHY executable path under a build directory."""
    return directory / 'bin' / 'bs_2G4_phy_v1'


def phy_ready_path(sim_dir: Path) -> Path:
    """Return the path the PHY creates once it is ready to accept devices."""
    return sim_dir / '2G4.phy.lock'


def device_lock_paths(sim_dir: Path, device_count: int) -> list[Path]:
    """Return the registration paths for devices numbered from zero."""
    return [device_lock_path(sim_dir, dev_id) for dev_id in range(device_count)]


def simulation_results_directory(build_dir: Path, sim_id: str) -> Path:
    """Return the output path used by the PHY for this simulation."""
    return simulation_directory(sim_id, root=build_dir / 'results')


def find_phy(directory: Path | str | None = None) -> Path:
    """Resolve `bin/bs_2G4_phy_v1` under `directory` or `BSIM_OUT_PATH`.

    Raises ValueError when no directory is configured or the executable is
    missing or not executable.
    """
    configured = directory or os.environ.get('BSIM_OUT_PATH')
    if not configured:
        raise ValueError(
            'set BSIM_OUT_PATH or pass directory=... to select a BabbleSim build'
        )
    binary = phy_binary(Path(configured).expanduser().resolve())
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError(f'BabbleSim PHY executable missing: {binary}')
    return binary


def _channel_model(channel: ChannelAttenuation[int] | None) -> str:
    return 'NtNcable' if channel is None else 'multiatt'


def phy_command(
    binary: Path,
    sim_id: str,
    device_count: int,
    *,
    channel: ChannelAttenuation[int] | None = None,
    dump: bool = False,
    crc_error_data: bool = False,
    modem: str = 'BLE_simple',
) -> list[str | Path]:
    """Build the PHY command for an independently owned process.

    Returns the argument list without launching anything. `channel=None`
    selects NtNcable; any ChannelAttenuation selects multiatt. Generated paths
    must be written with `write_attenuation_matrix()` first and passed as
    `ChannelAttenuation(matrix_file=...)`; PhySimulation and PhyProcess do
    this automatically.
    """
    if device_count < 1:
        raise ValueError('device_count must be positive')
    args: list[str | Path] = [
        binary,
        f'-s={sim_id}',
        f'-D={device_count}',
        f'-defmodem={modem}',
    ]
    if channel is not None:
        if channel.static_paths or channel.timed_paths:
            raise ValueError('write the attenuation paths to a matrix file first')
        args.extend(
            (
                f'-channel={_channel_model(channel)}',
                '-argschannel',
                f'-at={channel.default_attenuation_db}',
            )
        )
        if channel.extra_attenuation_db:
            args.append(f'-atextra={channel.extra_attenuation_db}')
        if channel.matrix_file is not None:
            args.append(f'-file={Path(channel.matrix_file).resolve()}')
        args.append('-argsmain')
    args.extend(('-dump', '-dump_imm') if dump else ('-nodump',))
    if crc_error_data:
        args.append('-crcerr_data')
    return args


class PhyProcess:
    """Own one fresh simulation and its process; existing simulations are never
    removed.

    Use as a synchronous context manager when the application allocates device
    IDs and coordinates startup itself. `device_count` is the total number of
    PHY participants; the other arguments match PhySimulation. Entering creates
    the state directory (FileExistsError if it exists), writes any generated
    attenuation matrix to `log_dir`, and starts the PHY with output in
    `log_dir/phy.log`. Then wait for `phy_ready_path(state_dir)`, connect the
    devices, and wait for `device_lock_paths(state_dir, device_count)`. Close
    the devices before exit. Exit stops the PHY if it is still running (after
    waiting up to 5 s on a clean exit), raises RuntimeError on a clean exit
    with a nonzero status, and removes the state directory.

    Attributes: `binary` (resolved executable), `process` (Popen after
    startup), `state_dir` (FIFO directory), `results_dir` (native output
    directory), plus the constructor settings.
    """

    def __init__(
        self,
        sim_id: str,
        device_count: int,
        *,
        directory: Path | str | None = None,
        log_dir: Path,
        dump: bool = False,
        crc_error_data: bool = False,
        modem: str = 'BLE_simple',
        channel: ChannelAttenuation[int] | None = None,
    ):
        if device_count < 1:
            raise ValueError('device_count must be positive')
        self.sim_id = sim_id
        self.device_count = device_count
        self.binary = find_phy(directory)
        self.log_dir = Path(log_dir)
        self.dump = dump
        self.crc_error_data = crc_error_data
        self.modem = modem
        self.channel = channel
        self.state_dir = simulation_directory(sim_id)
        self.results_dir = simulation_results_directory(
            self.binary.parent.parent, sim_id
        )
        self.process: subprocess.Popen | None = None
        self._output: BinaryIO | None = None

    @property
    def required_libraries(self) -> tuple[str, str]:
        """Build-relative paths of the modem and channel libraries."""
        return (
            f'lib/lib_2G4Modem_{self.modem}.so',
            f'lib/lib_2G4Channel_{_channel_model(self.channel)}.so',
        )

    def __enter__(self):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=False)
        try:
            channel = self.channel
            if channel is not None and (channel.static_paths or channel.timed_paths):
                matrix_file = write_attenuation_matrix(
                    self.log_dir,
                    static_paths=channel.static_paths,
                    timed_paths=channel.timed_paths,
                )
                channel = replace(
                    channel, matrix_file=matrix_file, static_paths=[], timed_paths=[]
                )
            self._output = (self.log_dir / 'phy.log').open('wb')
            self.process = subprocess.Popen(
                phy_command(
                    self.binary,
                    self.sim_id,
                    self.device_count,
                    channel=channel,
                    dump=self.dump,
                    crc_error_data=self.crc_error_data,
                    modem=self.modem,
                ),
                cwd=self.binary.parent,
                stdin=subprocess.DEVNULL,
                stdout=self._output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except BaseException:
            if self._output is not None:
                self._output.close()
            shutil.rmtree(self.state_dir, ignore_errors=True)
            raise
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            process = self.process
            if process is None:
                return
            if exc_type is None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            if exc_type is None and process.returncode != 0:
                raise RuntimeError(
                    f'PHY exited with status {process.returncode}; '
                    f'see {self.log_dir / "phy.log"}'
                )
        finally:
            if self._output is not None:
                self._output.close()
            shutil.rmtree(self.state_dir, ignore_errors=True)


__all__ = [
    'PhyProcess',
    'device_lock_paths',
    'find_phy',
    'missing_outputs',
    'phy_binary',
    'phy_command',
    'phy_ready_path',
    'simulation_results_directory',
]
