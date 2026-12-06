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
"""Bumble peers for UML integration scenarios.

Each Bumble Host runs in its Controller's thread. Functions that take a
``device`` run there, through ``BumbleHost.call()`` or ``submit()``; the
others run in ``main()``.
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from functools import partial
from pathlib import Path

import pytest

from bsworld.devices import BSController
from bsworld.topology import BluetoothTopology

try:
    from bumble import data_types
    from bumble.core import AdvertisingData
    from bumble.device import (
        AdvertisingEventProperties,
        AdvertisingParameters,
        AdvertisingSet,
        Device,
    )
    from bumble.hci import OwnAddressType

    from bsworld.bumble import BumbleHost, open_bumble_host
    from bsworld.remote import Channel, RemoteTask
except ModuleNotFoundError as exc:
    if exc.name != "bumble":
        raise
    pytest.skip(
        "Bumble is not installed; run: python -m pip install -e '.[bumble]'",
        allow_module_level=True,
    )

__all__ = [
    "AdvertisingData",
    "BumbleHost",
    "add_bumble_controller",
    "advertise",
    "advertising_data",
    "find_advertisement",
    "open_bumble_host",
    "scan_for",
    "start_advertising",
    "wait_for_advertisement",
]

_ADVERTISEMENT_TIMEOUT = 15.0


def advertising_data(name: str) -> bytes:
    return bytes(
        AdvertisingData(
            [
                data_types.Flags(
                    AdvertisingData.Flags.LE_GENERAL_DISCOVERABLE_MODE
                    | AdvertisingData.Flags.BR_EDR_NOT_SUPPORTED
                ),
                data_types.CompleteLocalName(name),
            ]
        )
    )


async def start_advertising(
    device: Device,
    *,
    data: bytes,
    connectable: bool = True,
    scan_response_data: bytes = b"",
    interval_min: float | None = None,
    interval_max: float | None = None,
) -> AdvertisingSet:
    """Start an upstream Bumble advertising set for a legacy scenario."""
    return await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=connectable,
                is_scannable=connectable or bool(scan_response_data),
                is_legacy=True,
            ),
            own_address_type=OwnAddressType.PUBLIC,
            primary_advertising_interval_min=(
                device.advertising_interval_min
                if interval_min is None
                else interval_min
            ),
            primary_advertising_interval_max=(
                device.advertising_interval_max
                if interval_max is None
                else interval_max
            ),
        ),
        advertising_data=data,
        scan_response_data=scan_response_data,
    )


async def _remove_advertising(device: Device, advertiser: AdvertisingSet) -> None:
    if advertiser.enabled:
        await advertiser.stop()
    await advertiser.remove()


async def advertise(stack: AsyncExitStack, host: BumbleHost, **options) -> None:
    """Advertise from ``host`` until ``stack`` closes; see ``start_advertising``."""
    advertiser = await host.call(partial(start_advertising, **options))
    stack.push_async_callback(host.call, _remove_advertising, advertiser)


async def find_advertisement(
    channel: Channel,
    device: Device,
    *,
    name: str | None = None,
    address: str | None = None,
    active: bool = False,
    timeout: float = _ADVERTISEMENT_TIMEOUT,
):
    """Scan, report ``"scanning"`` on ``channel``, and return the first match."""
    found = asyncio.get_running_loop().create_future()

    def on_advertisement(advertisement) -> None:  # noqa: ANN001
        if found.done():
            return
        if (
            name is not None
            and advertisement.data.get(AdvertisingData.Type.COMPLETE_LOCAL_NAME) != name
        ):
            return
        if (
            address is not None
            and advertisement.address.to_string(with_type_qualifier=False) != address
        ):
            return
        found.set_result(advertisement)

    device.on("advertisement", on_advertisement)
    try:
        await device.start_scanning(active=active, filter_duplicates=False)
        channel.send("scanning")
        return await asyncio.wait_for(found, timeout=timeout)
    finally:
        device.remove_listener("advertisement", on_advertisement)
        await device.stop_scanning()


async def scan_for(host: BumbleHost, **options) -> RemoteTask:
    """Start ``find_advertisement`` on ``host``; return once it is scanning."""
    task = host.submit(partial(find_advertisement, **options))
    assert await task.receive() == "scanning"
    return task


async def wait_for_advertisement(device: Device, name: str) -> object:
    found = asyncio.get_running_loop().create_future()

    def on_advertisement(advertisement) -> None:  # noqa: ANN001
        if (
            not found.done()
            and advertisement.data.get(AdvertisingData.Type.COMPLETE_LOCAL_NAME) == name
        ):
            found.set_result(advertisement)

    device.on("advertisement", on_advertisement)
    await device.start_scanning(active=False, filter_duplicates=False)
    try:
        return await asyncio.wait_for(found, timeout=_ADVERTISEMENT_TIMEOUT)
    finally:
        device.remove_listener("advertisement", on_advertisement)
        await device.stop_scanning()


def add_bumble_controller(
    topo: BluetoothTopology, role: str, address: str
) -> BSController:
    return topo.add_controller(
        public_address=address,
        log_subdir=Path("bumble") / role,
    )
