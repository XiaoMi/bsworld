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

from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from bs2g4phy import PhySimulation, StaticAttenuation, TimedAttenuation
from bsclock import BabbleSimClock
from bscontroller import EllisysCapture, RadioSession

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
    log_dir: Path
    controllers: list[BSController] = field(default_factory=list, init=False)
    channel_attenuation: ChannelAttenuation[PathEndpoint] | None = None
    interference_sources: dict[InterferenceRef, InterferenceSource] = field(
        default_factory=dict, init=False
    )
    _simulation: PhySimulation = field(init=False, repr=False)
    _resources: ExitStack = field(default_factory=ExitStack, init=False)
    _started: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self._simulation = PhySimulation(
            self.sim_id,
            directory=self.env.bsim_dir,
            log_dir=self.log_dir / "babblesim",
        )

    def add_controller(
        self,
        *,
        snoop_dir: Path,
        public_address: str | None = None,
        config: ControllerConfig | None = None,
        inbox_poll_us: int | None = None,
    ) -> BSController:
        if self._started:
            raise RuntimeError("cannot change participants after the layout is frozen")
        controller = BSController(
            self._simulation,
            capture_dir=snoop_dir,
            public_address=public_address,
            config=config,
            inbox_poll_us=inbox_poll_us,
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

    def start(self) -> BabbleSimClock:
        """Resolve the topology and start its radio session on wall time."""
        if self._started:
            raise RuntimeError("the layout is already frozen")
        if not self.controllers:
            raise RuntimeError("a simulation requires at least one BSController")
        self._started = True
        simulation = self._simulation
        clock_endpoint = simulation.add_device()
        interference_ids = {
            ref: simulation.add_interference(source)
            for ref, source in self.interference_sources.items()
        }
        simulation.configure_channel(self._resolve_channel(interference_ids))
        log(f"preparing bsim sim_id={self.sim_id}")
        with ExitStack() as startup:
            capture = EllisysCapture(simulation.log_dir / "ellisys.bttrp")
            startup.callback(capture.close)
            workers = []
            for controller in self.controllers:
                workers.append(
                    controller.create_worker(
                        capture, wall_clock_start=self.env.wall_clock_start
                    )
                )
                startup.callback(controller.release_worker)
            session = RadioSession(
                simulation,
                workers,
                controller_endpoints=[
                    controller.endpoint for controller in self.controllers
                ],
                clock_endpoint=clock_endpoint,
            )
            try:
                startup.enter_context(session)
            except (ValueError, FileExistsError) as error:
                raise BSWorldSetupError(str(error)) from error
            self._resources = startup.pop_all()
        return session.clock

    def finish(self) -> None:
        self._resources.close()
