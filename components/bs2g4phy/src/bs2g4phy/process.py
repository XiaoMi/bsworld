# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BabbleSim PHY executable discovery and process ownership."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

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
    configured = directory or os.environ.get('BSIM_OUT_PATH')
    if not configured:
        raise ValueError(
            'set BSIM_OUT_PATH or pass directory=... to select a BabbleSim build'
        )
    binary = phy_binary(Path(configured).expanduser().resolve())
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError(f'BabbleSim PHY executable missing: {binary}')
    return binary


def phy_command(
    binary: Path,
    sim_id: str,
    device_count: int,
    *,
    attenuation_db: float | None = None,
    extra_attenuation_db: float = 0,
    matrix_file: Path | None = None,
    dump: bool = False,
    modem: str = 'BLE_simple',
) -> list[str | Path]:
    """Build the PHY command for an independently owned process."""
    if device_count < 1:
        raise ValueError('device_count must be positive')
    args = [binary, f'-s={sim_id}', f'-D={device_count}', f'-defmodem={modem}']
    if attenuation_db is not None or extra_attenuation_db or matrix_file is not None:
        args.extend(('-channel=multiatt', '-argschannel'))
        if attenuation_db is not None:
            args.append(f'-at={attenuation_db}')
        if extra_attenuation_db:
            args.append(f'-atextra={extra_attenuation_db}')
        if matrix_file is not None:
            args.append(f'-file={matrix_file.resolve()}')
        args.append('-argsmain')
    args.extend(('-dump', '-dump_imm') if dump else ('-nodump',))
    return args


class PhyProcess:
    """Own one fresh simulation and its process; existing simulations are never
    removed.
    """

    def __init__(
        self,
        sim_id: str,
        device_count: int,
        *,
        directory: Path | str | None = None,
        log_dir: Path,
        attenuation_db: float | None = None,
        extra_attenuation_db: float = 0,
        matrix_file: Path | None = None,
        dump: bool = False,
        modem: str = 'BLE_simple',
    ):
        if device_count < 1:
            raise ValueError('device_count must be positive')
        self.sim_id = sim_id
        self.device_count = device_count
        self.binary = find_phy(directory)
        self.log_dir = Path(log_dir)
        self.attenuation_db = attenuation_db
        self.extra_attenuation_db = extra_attenuation_db
        self.matrix_file = matrix_file
        self.dump = dump
        self.modem = modem
        self.state_dir = simulation_directory(sim_id)
        self.results_dir = simulation_results_directory(
            self.binary.parent.parent, sim_id
        )
        self.process: subprocess.Popen | None = None
        self._output = None

    def __enter__(self):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=False)
        try:
            self._output = (self.log_dir / 'phy.log').open('wb')
            self.process = subprocess.Popen(
                phy_command(
                    self.binary,
                    self.sim_id,
                    self.device_count,
                    attenuation_db=self.attenuation_db,
                    extra_attenuation_db=self.extra_attenuation_db,
                    matrix_file=self.matrix_file,
                    dump=self.dump,
                    modem=self.modem,
                ),
                cwd=self.binary.parent,
                stdout=self._output,
                stderr=subprocess.STDOUT,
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
