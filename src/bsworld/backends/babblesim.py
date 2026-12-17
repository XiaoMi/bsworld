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

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from bs2g4phy import PhySimulation, StaticAttenuation, TimedAttenuation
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

    def add_controller(
        self,
        *,
        snoop_dir: Path,
        public_address: str | None = None,
        config: ControllerConfig | None = None,
        inbox_poll_us: int | None = None,
    ) -> BSController:
        controller = BSController(
            len(self.controllers),
            capture_dir=snoop_dir,
            public_address=public_address,
            config=config,
            inbox_poll_us=inbox_poll_us,
        )
        self.controllers.append(controller)
        return controller

    def add_interference_source(self, source: InterferenceSource) -> InterferenceRef:
        ref = InterferenceRef(len(self.interference_sources))
        self.interference_sources[ref] = source
        return ref

    def _resolve_channel(
        self, session: RadioSession, interference_ids: dict[InterferenceRef, int]
    ) -> ChannelAttenuation[int] | None:
        channel = self.channel_attenuation
        if channel is None:
            return None

        def resolve(endpoint: PathEndpoint) -> int:
            if isinstance(endpoint, int):
                return endpoint
            if isinstance(endpoint, BSController) and endpoint in self.controllers:
                reserved, _ = session.controllers[endpoint.controller_dev_id]
                return reserved.dev_id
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

    @contextmanager
    def open_session(self) -> Iterator[RadioSession]:
        """Translate the test scenario into a radio session and own its captures."""
        if not self.controllers:
            raise RuntimeError("a simulation requires at least one BSController")
        simulation = PhySimulation(
            self.sim_id,
            directory=self.env.bsim_dir,
            log_dir=self.log_dir / "babblesim",
        )
        log(f"preparing bsim sim_id={self.sim_id}")
        with ExitStack() as resources:
            capture = resources.enter_context(
                EllisysCapture(simulation.log_dir / "ellisys.bttrp")
            )
            workers = []
            for controller in self.controllers:
                workers.append(
                    controller.create_worker(
                        capture, wall_clock_start=self.env.wall_clock_start
                    )
                )
                resources.callback(controller.release_worker)
            session = RadioSession(simulation, workers)
            interference_ids = {
                ref: simulation.add_interference(source)
                for ref, source in self.interference_sources.items()
            }
            simulation.configure_channel(
                self._resolve_channel(session, interference_ids)
            )
            try:
                resources.enter_context(session)
            except (ValueError, FileExistsError) as error:
                raise BSWorldSetupError(str(error)) from error
            yield session
