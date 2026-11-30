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
"""BabbleSim backend: PHY, Controllers and interference.

Bring-up shape:
    1. verify configured BabbleSim artifacts.
    2. freeze the layout for Controllers, the framework clock and interference.
    3. clear stale simulation state and start the PHY.
    4. start Controller workers and interference devices.
    5. connect the pytest clock and wait for PHY registration.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from bs2g4phy import (
    BabbleSimClock,
    device_lock_paths,
    phy_binary,
    phy_command,
    phy_ready_path,
    simulation_results_directory,
    write_attenuation_matrix,
)
from bs2g4phy.interference import interference_command
from bscontroller import EllisysCapture

from ..deps import BSWorldSetupError, check_babblesim_ready
from ..devices.bscontroller import BSController
from ..devices.layout import DeviceLayout
from ..env import Env
from ..interference import (
    ChannelAttenuation,
    InterferenceRef,
    InterferenceSource,
    PathEndpoint,
)
from ..log import log, warn
from ..runtime.proc import Proc, ProcessManager
from ..runtime.wait import wait_for_path, wait_for_paths_async

if TYPE_CHECKING:
    from bscontroller import ControllerConfig


@dataclass
class BabbleSimBackend:
    env: Env
    sim_id: str
    controllers: list[BSController] = field(default_factory=list)
    channel_attenuation: ChannelAttenuation[PathEndpoint] | None = None
    interference_sources: dict[InterferenceRef, InterferenceSource] = field(
        default_factory=dict, init=False
    )
    _layout: DeviceLayout | None = field(default=None, init=False, repr=False)
    _ellisys_capture: EllisysCapture | None = field(
        default=None, init=False, repr=False
    )
    _phy_process: Proc | None = field(default=None, init=False, repr=False)
    _started: bool = False
    _owns_state_dir: bool = field(default=False, init=False, repr=False)
    clock: BabbleSimClock | None = None

    def _ensure_layout_mutable(self) -> None:
        """Reject registrations once PHY identities have been published.

        start() freezes the layout first, so this also covers a started backend.
        """
        if self._layout is not None:
            raise RuntimeError("cannot change participants after the layout is frozen")

    def add_controller(
        self,
        *,
        public_address: str | None = None,
        snoop_dir: Path | None = None,
        config: ControllerConfig | None = None,
        max_step_us: int | None = None,
    ) -> BSController:
        self._ensure_layout_mutable()
        dev_id = len(self.controllers)
        capture_dir = snoop_dir or self.env.log_dir / "controllers"
        ctl = BSController(
            controller_dev_id=dev_id,
            sim_id=self.sim_id,
            socket_dir=self.env.sim_dir(self.sim_id),
            public_address=public_address,
            hci_snoop_file=(capture_dir / f"hci{dev_id}.snoop").resolve(),
            rf_pcap_file=(capture_dir / f"radio{dev_id}.pcapng").resolve(),
            config=config,
            max_step_us=max_step_us,
        )
        self.controllers.append(ctl)
        return ctl

    def add_interference_source(self, source: InterferenceSource) -> InterferenceRef:
        """Record an interference device and return its topology-local reference."""
        self._ensure_layout_mutable()
        ref = InterferenceRef(len(self.interference_sources))
        self.interference_sources[ref] = source
        return ref

    def plan_devices(self) -> DeviceLayout:
        """Freeze the device id assignment for the registered topology.

        Device ids are derived from the registered participants, so the first
        caller after registration fixes the layout for the whole simulation.
        """
        if self._layout is None:
            self._layout = DeviceLayout(
                controllers=tuple(self.controllers),
                interference_refs=tuple(self.interference_sources),
            )
        return self._layout

    def check_deps_ready(self) -> None:
        check_babblesim_ready(
            self.env,
            use_attenuation=self.channel_attenuation is not None,
            interference_sources=self.interference_sources.values(),
        )

    def prepare(self) -> None:
        log(f"preparing bsim sim_id={self.sim_id}")
        state_dir = self.env.sim_dir(self.sim_id)
        try:
            state_dir.mkdir(parents=True)
        except FileExistsError:
            raise BSWorldSetupError(
                f"BabbleSim state already exists at {state_dir}. "
                "Use a fresh simulation ID."
            ) from None
        self._owns_state_dir = True

    async def start(
        self,
        pm: ProcessManager,
        *,
        log_dir: Path | None = None,
        ready_timeout: float = 30.0,
    ) -> None:
        log_dir = log_dir or self.env.log_dir
        bsim_log_dir = log_dir / "babblesim"
        if self._started:
            return
        if not self.controllers:
            raise RuntimeError("a simulation requires at least one BSController")
        self.check_deps_ready()
        layout = self.plan_devices()
        num_devs = layout.device_count

        # Spawn phy.
        phy_bin = phy_binary(self.env.bsim_dir)
        ca = self.channel_attenuation
        matrix_file = ca.matrix_file if ca else None
        if ca and (ca.static_paths or ca.timed_paths):
            resolve = layout.resolve_endpoint
            matrix_file = write_attenuation_matrix(
                bsim_log_dir,
                static_paths=[
                    (resolve(path.tx), resolve(path.rx), path.attenuation_db)
                    for path in ca.static_paths
                ],
                timed_paths=[
                    (
                        resolve(path.tx),
                        resolve(path.rx),
                        path.times_us,
                        path.attenuation_db,
                    )
                    for path in ca.timed_paths
                ],
            )
        phy_argv = phy_command(
            phy_bin,
            self.sim_id,
            num_devs,
            attenuation_db=ca.default_attenuation_db if ca else None,
            extra_attenuation_db=ca.extra_attenuation_db if ca else 0,
            matrix_file=Path(matrix_file) if matrix_file else None,
        )
        self.prepare()
        self._phy_process = pm.spawn(
            phy_bin.name,
            phy_argv,
            cwd=phy_bin.parent,
            log_dir=bsim_log_dir,
        )
        sim_dir = self.env.sim_dir(self.sim_id)
        wait_for_path(phy_ready_path(sim_dir), timeout=ready_timeout)
        log("phy ready")

        self.clock = BabbleSimClock.for_device(sim_dir, layout.clock_dev_id)

        capture = self._ellisys_capture = EllisysCapture(bsim_log_dir / "ellisys.bttrp")
        for ctl in self.controllers:
            await ctl.start(ellisys_capture=capture)

        for ref, src in self.interference_sources.items():
            dev_id = layout.interference_dev_id(ref)
            argv = interference_command(
                src, sim_id=self.sim_id, dev_id=dev_id, bin_dir=phy_bin.parent
            )
            pm.spawn(
                f"interf_{dev_id}",
                argv,
                cwd=phy_bin.parent,
                log_dir=bsim_log_dir,
            )
        self._started = True

    async def stop_controllers(self) -> None:
        """Release Controller runtimes before terminating the shared PHY."""
        results = await asyncio.gather(
            *(ctl.stop() for ctl in self.controllers), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    def device_lock_paths(self) -> list[Path]:
        return device_lock_paths(
            self.env.sim_dir(self.sim_id), self.plan_devices().device_count
        )

    async def wait_for_devices_registered(self, *, timeout: float = 30.0) -> None:
        locks = self.device_lock_paths()
        log(f"waiting for {len(locks)} BabbleSim device lock(s)")
        if self.clock is not None:
            connecting = asyncio.create_task(self.clock.connect(timeout))
            phy = self._phy_process
            try:
                while not connecting.done():
                    if phy is not None and not phy.alive():
                        raise RuntimeError(
                            "BabbleSim PHY exited before clock connection"
                        )
                    await asyncio.wait((connecting,), timeout=0.01)
                await connecting
            finally:
                connecting.cancel()
                await asyncio.gather(connecting, return_exceptions=True)
        await wait_for_paths_async(locks, timeout=timeout)
        log("all devices registered to phy")

    async def wait_for_hci_sockets(self, *, timeout: float = 30.0) -> None:
        socks = [ctl.hci_sock for ctl in self.controllers]
        if not socks:
            return
        log(f"waiting for {len(socks)} hci socket(s)")
        await wait_for_paths_async(socks, timeout=timeout)
        log("hci socket(s) bound")

    def finish(self) -> None:
        """Release the clock and finish the trace after the Controllers stop."""
        self._phy_process = None
        if self.clock is not None:
            try:
                self.clock.close()
            except Exception as exc:
                warn(f"simulation clock close failed: {exc}")
            finally:
                self.clock = None
        capture, self._ellisys_capture = self._ellisys_capture, None
        try:
            if capture is not None:
                capture.close()
        except (OSError, ValueError) as exc:
            warn(f"Ellisys capture failed for {self.sim_id}: {exc}")
        finally:
            self.cleanup_sim_artifacts()

    def cleanup_sim_artifacts(self) -> None:
        if not self._owns_state_dir:
            return
        self._owns_state_dir = False
        shutil.rmtree(self.env.sim_dir(self.sim_id), ignore_errors=True)
        if self.env.bsim_dir is not None:
            results_dir = simulation_results_directory(self.env.bsim_dir, self.sim_id)
            shutil.rmtree(results_dir, ignore_errors=True)
