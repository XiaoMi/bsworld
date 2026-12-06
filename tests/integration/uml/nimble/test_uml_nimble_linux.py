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

"""Apache NimBLE Linux port running inside a UML guest on simulated time."""

from __future__ import annotations

from contextlib import AsyncExitStack
from pathlib import Path
from shlex import quote

from tests.integration.uml.bumble_peer import (
    add_bumble_controller,
    open_bumble_host,
    scan_for,
)
from tests.integration.uml.common import (
    add_uml_controller,
    open_uml_guest,
    require_guest_program,
)

from bsworld.topology import BluetoothTopology

_NIMBLE_ADDRESS = "AA:BB:CC:DD:EE:FE"
_NIMBLE_NAME = "nimble"
_BUMBLE_CENTRAL_ADDRESS = "F0:F1:F2:F3:F4:12"
_LOG_SUBDIR = Path("uml") / "nimble"
_TIMEOUT = 20.0


async def _connect(device, address):
    """Connect to ``address``, then disconnect; return the connection handle."""
    connection = await device.connect(address, timeout=_TIMEOUT)
    try:
        return connection.handle
    finally:
        await connection.disconnect()


async def test_uml_nimble_linux_advertises_and_accepts_connection(
    topo: BluetoothTopology,
) -> None:
    nimble = require_guest_program(
        "BSWORLD_UML_NIMBLE_BIN", "/opt/bsworld/nimble-linux"
    )
    controller = add_uml_controller(topo, _NIMBLE_ADDRESS, log_subdir=_LOG_SUBDIR)
    central_ctl = add_bumble_controller(
        topo, "uml_nimble_central", _BUMBLE_CENTRAL_ADDRESS
    )
    topo.set_channel_attenuation(default_db=45.0)
    await topo.start()

    async def main() -> None:
        async with AsyncExitStack() as stack:
            guest = await open_uml_guest(
                stack, topo, controller, label="uml_nimble", log_subdir=_LOG_SUBDIR
            )
            central = await open_bumble_host(stack, central_ctl, "uml_nimble_central")
            scan = await scan_for(central, name=_NIMBLE_NAME, timeout=_TIMEOUT)
            await guest.shell.run(f"{quote(str(nimble))} 0 &")
            advertisement = await scan
            address = advertisement.address
            assert address.to_string(with_type_qualifier=False) == _NIMBLE_ADDRESS
            assert await central.call(_connect, address) is not None

    await topo.run(main)
