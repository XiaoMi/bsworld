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
"""Attach Bluetooth Controllers and captures to one PHY simulation."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from bs2g4phy import BabbleSimClock, PhySimulation, StaticAttenuation, TimedAttenuation
from bscontroller import EllisysCapture

from ..devices.bscontroller import BSController
from ..env import Env
from ..errors import BSWorldSetupError
from ..interference import (
    ChannelAttenuation,
    InterferenceRef,
    InterferenceSource,
    PathEndpoint,
)
from ..log import log

if TYPE_CHECKING:
    from bscontroller import ControllerConfig


@dataclass
class BabbleSimBackend:
    env: Env
    sim_id: str
    socket_dir: Path
    log_dir: Path | None = None
    controllers: list[BSController] = field(default_factory=list, init=False)
    channel_attenuation: ChannelAttenuation[PathEndpoint] | None = None
    interference_sources: dict[InterferenceRef, InterferenceSource] = field(
        default_factory=dict, init=False
    )
    _simulation: PhySimulation = field(init=False, repr=False)
    _resources: AsyncExitStack = field(default_factory=AsyncExitStack, init=False)
    _started: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self._simulation = PhySimulation(
            self.sim_id,
            directory=self.env.bsim_dir,
            log_dir=(self.log_dir or self.env.log_dir) / "babblesim",
        )

    @property
    def clock(self) -> BabbleSimClock | None:
        return self._simulation.clock

    def add_controller(
        self,
        *,
        public_address: str | None = None,
        snoop_dir: Path | None = None,
        config: ControllerConfig | None = None,
        max_step_us: int | None = None,
    ) -> BSController:
        if self._started:
            raise RuntimeError("cannot change participants after the layout is frozen")
        controller = BSController(
            self._simulation,
            socket_dir=self.socket_dir,
            capture_dir=snoop_dir or self.env.log_dir / "controllers",
            public_address=public_address,
            config=config,
            max_step_us=max_step_us,
        )
        self.controllers.append(controller)
        return controller

    def add_interference_source(self, source: InterferenceSource) -> InterferenceRef:
        if self._started:
            raise RuntimeError("cannot change participants after the layout is frozen")
        ref = InterferenceRef(len(self.interference_sources))
        self.interference_sources[ref] = source
        return ref

    def _resolve_channel(
        self, interference_ids: dict[InterferenceRef, int]
    ) -> ChannelAttenuation[int] | None:
        channel = self.channel_attenuation
        if channel is None:
            return None

        def resolve(endpoint: PathEndpoint) -> int:
            if isinstance(endpoint, int):
                return endpoint
            if isinstance(endpoint, BSController) and endpoint in self.controllers:
                return endpoint.controller_dev_id
            if isinstance(endpoint, InterferenceRef) and endpoint in interference_ids:
                return interference_ids[endpoint]
            raise ValueError(
                f"attenuation endpoint {endpoint!r} is outside the topology"
            )

        return ChannelAttenuation(
            default_attenuation_db=channel.default_attenuation_db,
            extra_attenuation_db=channel.extra_attenuation_db,
            matrix_file=channel.matrix_file,
            static_paths=[
                StaticAttenuation(
                    resolve(path.tx), resolve(path.rx), path.attenuation_db
                )
                for path in channel.static_paths
            ],
            timed_paths=[
                TimedAttenuation(
                    resolve(path.tx),
                    resolve(path.rx),
                    path.times_us,
                    path.attenuation_db,
                )
                for path in channel.timed_paths
            ],
        )

    async def start(self) -> BabbleSimClock | None:
        if not self.controllers:
            raise RuntimeError("a simulation requires at least one BSController")
        self._started = True
        simulation = self._simulation
        simulation.add_clock()
        interference_ids = {
            ref: simulation.add_interference(source)
            for ref, source in self.interference_sources.items()
        }
        simulation.configure_channel(self._resolve_channel(interference_ids))
        log(f"preparing bsim sim_id={self.sim_id}")
        try:
            await self._resources.enter_async_context(simulation)
        except (ValueError, FileExistsError) as error:
            raise BSWorldSetupError(str(error)) from error
        capture = EllisysCapture(simulation.log_dir / "ellisys.bttrp")
        self._resources.callback(capture.close)
        for controller in self.controllers:
            await controller.start(ellisys_capture=capture)
        return await simulation.synchronize()

    async def stop_controllers(self) -> None:
        """Release Controller runtimes before terminating the shared PHY."""
        results = await asyncio.gather(
            *(ctl.stop() for ctl in self.controllers), return_exceptions=True
        )
        failures = [result for result in results if isinstance(result, Exception)]
        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, Exception):
                for failure in failures:
                    result.add_note(f"Controller shutdown also failed: {failure!r}")
                raise result
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup("Controller shutdown failed", failures)

    async def finish(self) -> None:
        await self._resources.aclose()
