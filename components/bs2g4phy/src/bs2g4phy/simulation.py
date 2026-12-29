# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Device allocation and lifecycle for one native PHY simulation."""

from __future__ import annotations

import itertools
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path

from ._transport import device_prefix
from .channel import ChannelAttenuation, StaticAttenuation, TimedAttenuation
from .device import PhyEndpoint, simulation_directory
from .interference import InterferenceSource, interference_binary, interference_command
from .process import PhyProcess, device_lock_paths, missing_outputs, phy_ready_path
from .protocol import BSIM_CONNECT_RETRY_SECONDS, BSIM_CONNECT_TIMEOUT_SECONDS

# Grace window to confirm the PHY moved past a zero-exit interference process
# rather than leaving its registration FIFOs open and blocked.
_CLEAN_EXIT_CONFIRM_SECONDS = 0.05


class PhySimulation:
    """Allocate device IDs in registration order and own the native processes.

    Attributes: `sim_id` and `log_dir` (resolved at construction).
    """

    def __init__(
        self,
        sim_id: str,
        *,
        log_dir: Path,
        directory: Path | str | None = None,
        channel: ChannelAttenuation[int] | None = None,
        modem: str = 'BLE_simple',
        dump: bool = False,
        crc_error_data: bool = False,
    ):
        self.sim_id = sim_id
        self.log_dir = Path(log_dir).resolve()
        self._state_dir = simulation_directory(sim_id)
        self._channel = channel
        self._directory = directory
        self._modem = modem
        self._dump = dump
        self._crc_error_data = crc_error_data
        self._device_count = 0
        self._endpoints: dict[int, PhyEndpoint] = {}
        self._interference: list[tuple[int, InterferenceSource]] = []
        self._interference_processes: dict[int, tuple[subprocess.Popen, Path]] = {}
        self._started = False
        self._phy: PhyProcess | None = None
        self._resources = ExitStack()

    @property
    def state_dir(self) -> Path:
        """The native FIFO directory, /tmp/bs_<user>/<sim_id>."""
        return self._state_dir

    @property
    def channel(self) -> ChannelAttenuation[int] | None:
        """The current attenuation configuration, or None for NtNcable."""
        return self._channel

    def configure_channel(self, channel: ChannelAttenuation[int] | None) -> None:
        """Set attenuation after resolving participant IDs and before startup."""
        if self._started:
            raise RuntimeError('cannot change channel after the PHY layout is frozen')
        self._channel = channel

    def _reserve_device_id(self) -> int:
        if self._started:
            raise RuntimeError('cannot add a device after the PHY layout is frozen')
        dev_id = self._device_count
        self._device_count += 1
        return dev_id

    def add_device(self) -> PhyEndpoint:
        """Reserve and return an endpoint for a caller-managed participant."""
        dev_id = self._reserve_device_id()
        endpoint = PhyEndpoint(dev_id, self.state_dir)
        self._endpoints[dev_id] = endpoint
        return endpoint

    def owns_endpoint(self, endpoint: PhyEndpoint) -> bool:
        """Return whether ``endpoint`` was reserved by this simulation instance."""
        return self._endpoints.get(endpoint.dev_id) is endpoint

    def add_interference(self, source: InterferenceSource) -> int:
        """Register a managed interference process and return its device ID."""
        dev_id = self._reserve_device_id()
        self._interference.append((dev_id, source))
        return dev_id

    @property
    def results_dir(self) -> Path:
        """The native output directory; available only inside the context."""
        if self._phy is None:
            raise RuntimeError('the PHY is not running')
        return self._phy.results_dir

    def __enter__(self) -> PhySimulation:
        if self._started:
            raise RuntimeError('the PHY layout is already frozen')
        if self.channel is not None:
            paths: itertools.chain[StaticAttenuation[int] | TimedAttenuation[int]] = (
                itertools.chain(self.channel.static_paths, self.channel.timed_paths)
            )
            for path in paths:
                for endpoint in (path.tx, path.rx):
                    if isinstance(endpoint, bool) or not isinstance(endpoint, int):
                        raise TypeError(f'invalid attenuation endpoint: {endpoint!r}')
                    if not 0 <= endpoint < self._device_count:
                        raise ValueError(
                            f'attenuation endpoint {endpoint} is outside '
                            f'0..{self._device_count - 1}'
                        )
        phy = PhyProcess(
            self.sim_id,
            self._device_count,
            directory=self._directory,
            log_dir=self.log_dir,
            channel=self.channel,
            modem=self._modem,
            dump=self._dump,
            crc_error_data=self._crc_error_data,
        )
        build_dir = phy.binary.parent.parent
        required = list(phy.required_libraries)
        required.extend(
            dict.fromkeys(
                interference_binary(source, phy.binary.parent)
                .relative_to(build_dir)
                .as_posix()
                for _, source in self._interference
            )
        )
        missing = missing_outputs(build_dir, required)
        if missing:
            raise ValueError(
                'BabbleSim build outputs are missing: ' + ', '.join(missing)
            )
        self._started = True
        try:
            self._phy = self._resources.enter_context(phy)
            self._wait_for_phy_ready()
            # The PHY opens FIFOs in device ID order. All native participants
            # must be joining before the caller connects its own devices.
            for dev_id, source in self._interference:
                self._start_interference(phy.binary.parent, dev_id, source)
            return self
        except BaseException as error:
            try:
                self.__exit__(type(error), error, error.__traceback__)
            except Exception as cleanup_error:
                error.add_note(f'PHY startup cleanup failed: {cleanup_error}')
            raise

    def synchronize(self) -> None:
        """Block until every participant has registered with the PHY.

        Start your participants first, from other threads if they connect
        concurrently: the PHY opens their FIFOs in device ID order. Raises
        RuntimeError if the PHY or an interference process exits before
        registration is confirmed.
        """
        locks = device_lock_paths(self.state_dir, self._device_count)
        deadline = time.monotonic() + BSIM_CONNECT_TIMEOUT_SECONDS
        registered: set[int] = set()
        exited_clean_since: dict[int, float] = {}
        while True:
            self._require_phy('device registration')
            now = time.monotonic()
            for dev_id in range(self._device_count):
                if dev_id in registered:
                    continue
                proc_info = self._interference_processes.get(dev_id)
                rc = proc_info[0].poll() if proc_info is not None else None
                if rc is not None and rc != 0:
                    assert proc_info is not None
                    raise RuntimeError(
                        f'BabbleSim interference device {dev_id} exited with '
                        f'status {rc} before device registration. See {proc_info[1]}'
                    )
                if locks[dev_id].exists():
                    registered.add(dev_id)
                    exited_clean_since.pop(dev_id, None)
                    continue
                if rc is None:
                    continue
                assert proc_info is not None
                if self._device_fifos_exist(dev_id):
                    raise RuntimeError(
                        f'BabbleSim interference device {dev_id} exited with '
                        f'status 0 before device registration. See {proc_info[1]}'
                    )
                # The PHY opens FIFOs in ascending ID order: any later device
                # showing a lock or FIFO proves the PHY already moved past dev_id.
                if any(
                    locks[later].exists() or self._device_fifos_exist(later)
                    for later in range(dev_id + 1, self._device_count)
                ):
                    registered.add(dev_id)
                    continue
                first_seen = exited_clean_since.setdefault(dev_id, now)
                if (
                    all(prev in registered for prev in range(dev_id))
                    and now - first_seen >= _CLEAN_EXIT_CONFIRM_SECONDS
                ):
                    registered.add(dev_id)
            if len(registered) == self._device_count:
                return
            if now >= deadline:
                missing = [
                    locks[dev_id]
                    for dev_id in range(self._device_count)
                    if dev_id not in registered
                ]
                raise TimeoutError(
                    f'timed out waiting for device registration: {missing}'
                )
            time.sleep(BSIM_CONNECT_RETRY_SECONDS)

    def _device_fifos_exist(self, dev_id: int) -> bool:
        prefix = device_prefix(self.state_dir, dev_id)
        return Path(f'{prefix}.dtp').exists() or Path(f'{prefix}.ptd').exists()

    def _require_phy(self, stage: str) -> None:
        phy = self._phy
        if phy is None:
            raise RuntimeError('the PHY is not running')
        process = phy.process
        assert process is not None
        if process.poll() is not None:
            raise RuntimeError(
                f'BabbleSim PHY exited before {stage}. See {phy.log_dir / "phy.log"}'
            )

    def _wait_for_phy_ready(self) -> None:
        ready = phy_ready_path(self.state_dir)
        deadline = time.monotonic() + BSIM_CONNECT_TIMEOUT_SECONDS
        while not ready.exists():
            self._require_phy('PHY readiness')
            if time.monotonic() >= deadline:
                raise TimeoutError(f'timed out waiting for PHY readiness: {[ready]}')
            time.sleep(BSIM_CONNECT_RETRY_SECONDS)

    def _start_interference(
        self, bin_dir: Path, dev_id: int, source: InterferenceSource
    ) -> None:
        args = interference_command(
            source, sim_id=self.sim_id, dev_id=dev_id, bin_dir=bin_dir
        )
        log_path = self.log_dir / f'interf_{dev_id}.log'
        output = self._resources.enter_context(log_path.open('wb'))
        child = subprocess.Popen(
            args,
            cwd=bin_dir,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self._interference_processes[dev_id] = (child, log_path)
        self._resources.callback(self._stop_interference, child)

    @staticmethod
    def _stop_interference(child: subprocess.Popen) -> None:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)

    def __exit__(self, exc_type, exc, traceback) -> None:
        self._phy = None
        self._interference_processes.clear()
        self._resources.__exit__(exc_type, exc, traceback)


__all__ = ['PhySimulation']
