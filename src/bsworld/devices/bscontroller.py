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
"""Python Controller on its own thread, with its Host in that thread."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import InitVar, dataclass, field
from pathlib import Path
from string import hexdigits
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from datetime import datetime

    from bs2g4phy import PhyEndpoint, PhySimulation
    from bscontroller import (
        ControllerConfig,
        EllisysCapture,
        HostPort,
        RadioController,
    )

    from ..remote import RemoteTask

T = TypeVar("T")


def _normalize_controller_address(address: str) -> str:
    parts = address.split(":")
    if len(parts) != 6 or any(
        len(part) != 2 or any(char not in hexdigits for char in part) for part in parts
    ):
        raise ValueError("controller address must use AA:BB:CC:DD:EE:FF format")
    if all(part == "00" for part in parts):
        raise ValueError("controller address must not be all zero")
    return address.upper()


@dataclass(eq=False, repr=False)
class BSController:
    """One PHY participant running in its own thread, with its Host.

    The Host runs in the Controller's thread: run code there with ``call()``,
    ``submit()`` and ``post()``, and connect the Host through ``host_port()``.
    The Controller writes ``hci<N>.snoop`` and ``radio<N>.pcapng`` to
    ``capture_dir``, where ``N`` is its PHY device ID.

    ``config`` is a ``bscontroller.ControllerConfig`` with this Controller's
    Controller-defined values (buffers, list sizes, limits).
    """

    simulation: InitVar[PhySimulation]
    capture_dir: InitVar[Path]
    public_address: str | None = None
    inbox_poll_us: int | None = None
    config: ControllerConfig | None = None
    hci_snoop_file: Path = field(init=False)
    rf_pcap_file: Path = field(init=False)
    _endpoint: PhyEndpoint = field(init=False)
    _worker: RadioController | None = field(default=None, init=False, repr=False)

    def __post_init__(self, simulation: PhySimulation, capture_dir: Path) -> None:
        if self.public_address is not None:
            self.public_address = _normalize_controller_address(self.public_address)
        if self.inbox_poll_us is not None and (
            type(self.inbox_poll_us) is not int or self.inbox_poll_us <= 0
        ):
            raise ValueError("inbox_poll_us must be a positive integer")
        if self.config is not None:
            from bscontroller import ControllerConfig

            if not isinstance(self.config, ControllerConfig):
                raise TypeError("config must be a bscontroller.ControllerConfig")
        self._endpoint = simulation.add_device()
        dev_id = self.controller_dev_id
        self.hci_snoop_file = (capture_dir / f"hci{dev_id}.snoop").resolve()
        self.rf_pcap_file = (capture_dir / f"radio{dev_id}.pcapng").resolve()

    def __repr__(self) -> str:
        return f"<BSController dev{self.controller_dev_id}>"

    @property
    def endpoint(self) -> PhyEndpoint:
        """The reserved endpoint assigned by the topology."""
        return self._endpoint

    @property
    def controller_dev_id(self) -> int:
        return self._endpoint.dev_id

    @property
    def address(self) -> str:
        """The public address, or ``F0:F1:F2`` and the PHY device ID by default."""
        dev_id = self.controller_dev_id
        return self.public_address or (
            f"F0:F1:F2:{(dev_id >> 16) & 255:02X}:"
            f"{(dev_id >> 8) & 255:02X}:{dev_id & 255:02X}"
        )

    def create_worker(
        self,
        ellisys_capture: EllisysCapture,
        *,
        wall_clock_start: datetime | None = None,
    ) -> RadioController:
        """Create the ``RadioController`` that a ``RadioSession`` starts and closes."""
        from bscontroller import RadioController

        if self._worker is not None:
            raise RuntimeError(f"{self!r} already has a worker")
        options: dict[str, Any] = {}
        if self.inbox_poll_us is not None:
            options["inbox_poll_us"] = self.inbox_poll_us
        if wall_clock_start is not None:
            options["wall_clock_start"] = wall_clock_start
        self._worker = RadioController(
            f"hci{self.controller_dev_id}",
            self.address,
            hci_snoop_file=self.hci_snoop_file,
            rf_pcap_file=self.rf_pcap_file,
            ellisys_capture=ellisys_capture,
            config=self.config,
            **options,
        )
        return self._worker

    def release_worker(self) -> None:
        """Drop the worker after its session has closed it."""
        self._worker = None

    def _started(self) -> RadioController:
        if self._worker is None:
            raise RuntimeError(f"{self!r} is not started")
        return self._worker

    async def host_port(self) -> HostPort:
        """The in-thread Host's HCI transport; await it on the Controller's loop."""
        return await self._started().host_port()

    def submit(
        self, function: Callable[..., Awaitable[T]], *args: Any
    ) -> RemoteTask[T]:
        """Run ``function(channel, *args)`` on the Controller's loop.

        See ``bsworld.remote.submit``.
        """
        from ..remote import submit

        return submit(self._started(), function, *args)

    async def call(self, function: Callable[..., Awaitable[T]], *args: Any) -> T:
        """Run ``function(*args)`` on the Controller's loop and return its result."""
        return await self._started().call(function, *args)

    def post(self, function: Callable[..., object], *args: Any) -> None:
        """Call ``function(*args)`` soon on the Controller's loop, without waiting."""
        self._started().post(function, *args)
