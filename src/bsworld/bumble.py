# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Bumble Hosts that run in their Controller's thread.

Requires the ``bumble`` extra. ``main()`` never touches a Bumble object: it
sends the Host functions that run on the Controller's loop, and gets their
results back.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from bumble.device import Device, DeviceConfiguration

    from .devices import BSController
    from .remote import RemoteTask

T = TypeVar("T")

__all__ = ["BumbleHost", "open_bumble_host"]


class BumbleHost:
    """A Bumble ``Device`` on its Controller's loop, driven from ``main()``.

    ``call(function, *args)`` runs ``function(device, *args)`` there and
    returns its result. ``submit(function, *args)`` runs
    ``function(channel, device, *args)`` and returns a ``RemoteTask`` at once;
    the coroutine and ``main()`` exchange messages through it. Return plain
    values; a Bumble object that comes back may only be passed to later calls.
    """

    def __init__(self, controller: BSController, device: Device) -> None:
        self.controller = controller
        self._device = device

    async def call(self, function: Callable[..., Awaitable[T]], *args: Any) -> T:
        return await self.controller.call(function, self._device, *args)

    def submit(
        self, function: Callable[..., Awaitable[T]], *args: Any
    ) -> RemoteTask[T]:
        return self.controller.submit(
            lambda channel: function(channel, self._device, *args)
        )


async def open_bumble_host(
    stack: AsyncExitStack,
    controller: BSController,
    name: str,
    *,
    address: str | None = None,
    config: DeviceConfiguration | None = None,
) -> BumbleHost:
    """Power on a Bumble Device as the in-thread Host of ``controller``.

    The Device uses ``address``, by default the Controller's public address,
    and powers off when ``stack`` closes.
    """
    from bumble.device import Device
    from bumble.hci import Address
    from bumble.host import Host

    created: list[tuple[Device, Any]] = []

    async def create() -> Device:
        port = await controller.host_port()
        bumble_host = Host()
        device = Device(
            name=name,
            address=Address(address or controller.address),
            config=config,
            host=bumble_host,
        )
        connection = port.attach(bumble_host)
        try:
            bumble_host.set_packet_sink(connection)
            await device.power_on()
        except BaseException:
            connection.close()
            raise
        created.append((device, connection))
        return device

    async def close(device: Device, connection: Any) -> None:
        try:
            await device.power_off()
        finally:
            connection.close()

    call_task = asyncio.create_task(controller.call(create))
    try:
        device = await asyncio.shield(call_task)
    except asyncio.CancelledError:
        call_task.cancel()
        try:
            await call_task
        except BaseException:
            pass
        if created:
            created_device, created_connection = created.pop()
            await controller.call(close, created_device, created_connection)
        raise
    _, connection = created.pop()
    stack.push_async_callback(controller.call, close, device, connection)
    return BumbleHost(controller, device)
