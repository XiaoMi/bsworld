# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run the Zephyr native_sim shell in a UML guest with a Bumble peer.

Each fixture configures and starts the topology on wall time, then returns a
``ZephyrScenario``. ``await zephyr.run(main)`` opens the guest and the Bumble
peers in the simulation thread and runs ``main(peer)`` there.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
)
from pathlib import Path
from random import Random
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypeVar

import pytest
from tests.integration.uml.common import (
    add_uml_controller,
    open_uml_guest,
    require_bumble,
    require_guest_program,
)
from tests.integration.uml.zephyr.shell import initialize_shell

from bsworld.topology import BluetoothTopology

if TYPE_CHECKING:
    from bumble.device import Device

_LOG_SUBDIR = Path("uml/zephyr")

T = TypeVar("T")


class ZephyrScenario:
    """Settings for running a Zephyr shell guest with Bumble peers."""

    def __init__(
        self,
        topo: BluetoothTopology,
        open_peers: Callable[[], AbstractAsyncContextManager[SimpleNamespace]],
    ) -> None:
        self.topo = topo
        self._open_peers = open_peers

    async def run(self, main: Callable[[SimpleNamespace], Awaitable[T]]) -> T:
        """Open the peers in the simulation thread and return ``main(peer)``."""

        async def simulate() -> T:
            async with self._open_peers() as peer:
                return await main(peer)

        return await self.topo.run(simulate)


def _configure(
    topo,
    monkeypatch,
    *,
    with_periodic_advertiser=False,
    bumble_config=None,
    prepare: Callable[[Device], Awaitable[None]] | None = None,
) -> ZephyrScenario:
    require_bumble(allow_module_level=False)
    from bumble import crypto
    from tests.integration.uml.bumble_peer import open_bumble_host
    from tests.integration.uml.zephyr.peer import PERIODIC_ADVERTISER_ADDRESS

    # Fixed test inputs include Bumble's SMP nonces and P-256 key.
    random = Random(42)
    monkeypatch.setattr(crypto, "r", lambda: random.randbytes(16))
    monkeypatch.setattr(
        crypto.EccKey,
        "generate",
        classmethod(lambda cls: cls.from_private_key_bytes(bytes(31) + b"\x01")),
    )
    program = require_guest_program(
        "BSWORLD_UML_ZEPHYR_BIN", "/opt/bsworld/zephyr-shell"
    )
    zephyr_controller = add_uml_controller(
        topo, "F0:F1:F2:F3:F4:02", log_subdir=_LOG_SUBDIR
    )
    controller = topo.add_controller(
        public_address="F0:F1:F2:F3:F4:01", log_subdir="bumble"
    )
    advertiser_controller = None
    if with_periodic_advertiser:
        advertiser_controller = topo.add_controller(
            public_address=PERIODIC_ADVERTISER_ADDRESS, log_subdir="periodic-advertiser"
        )
    topo.set_channel_attenuation(default_db=45)

    @asynccontextmanager
    async def open_peers():
        async with AsyncExitStack() as stack:
            shell = await open_uml_guest(
                stack, topo, zephyr_controller, label="zephyr", log_subdir=_LOG_SUBDIR
            )
            await initialize_shell(shell, program)
            bumble = await open_bumble_host(
                stack, controller, "Bumble peer", config=bumble_config
            )
            await bumble.call(_prepare_pairing)
            if prepare is not None:
                await bumble.call(prepare)
            advertiser = None
            if advertiser_controller is not None:
                advertiser = await open_bumble_host(
                    stack, advertiser_controller, "Periodic advertiser"
                )
            yield SimpleNamespace(
                shell=shell, bumble=bumble, stack=stack, advertiser=advertiser
            )

    return ZephyrScenario(topo, open_peers)


async def _prepare_pairing(device: Device) -> None:
    from bumble import pairing
    from bumble.keys import MemoryKeyStore

    device.keystore = MemoryKeyStore()
    device.pairing_config_factory = lambda _: pairing.PairingConfig(mitm=False)


async def _add_central_address_resolution(device: Device) -> None:
    from bumble.gatt import (
        GATT_CENTRAL_ADDRESS_RESOLUTION__CHARACTERISTIC,
        Characteristic,
    )
    from bumble.profiles.gap import GenericAccessService

    # Zephyr reads this GAP characteristic before using directed RPAs.
    gap_service = GenericAccessService(device.name)
    gap_service.characteristics.append(
        Characteristic(
            GATT_CENTRAL_ADDRESS_RESOLUTION__CHARACTERISTIC,
            Characteristic.Properties.READ,
            Characteristic.Permissions.READABLE,
            b"\x01",
        )
    )
    device.add_service(gap_service)


@pytest.fixture
def zephyr(topo, monkeypatch):
    return _configure(topo, monkeypatch)


@pytest.fixture
def zephyr_with_privacy_peer(topo, monkeypatch):
    require_bumble(allow_module_level=False)
    from bumble.device import DeviceConfiguration

    config = DeviceConfiguration(irk=bytes(range(1, 17)), gap_service_enabled=False)
    return _configure(
        topo,
        monkeypatch,
        bumble_config=config,
        prepare=_add_central_address_resolution,
    )


@pytest.fixture
def zephyr_with_advertiser(topo, monkeypatch):
    return _configure(topo, monkeypatch, with_periodic_advertiser=True)
