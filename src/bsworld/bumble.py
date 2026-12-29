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
from contextlib import AsyncExitStack, suppress
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from bumble.device import Device, DeviceConfiguration

    from .devices import BSController
    from .remote import Channel, RemoteTask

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

    async def serve(channel: Channel) -> None:
        stop_task = asyncio.create_task(channel.receive())
        try:
            port = await controller.host_port()
            await asyncio.sleep(0)
            if stop_task.done():
                return
            bumble_host = Host()
            device = Device(
                name=name,
                address=Address(address or controller.address),
                config=config,
                host=bumble_host,
            )
            connection = port.attach(bumble_host)
            powered = False
            try:
                bumble_host.set_packet_sink(connection)
                power_task = asyncio.create_task(device.power_on())
                done, _ = await asyncio.wait(
                    (power_task, stop_task), return_when=asyncio.FIRST_COMPLETED
                )
                if power_task in done:
                    power_task.result()
                    powered = True
                    if not stop_task.done():
                        channel.send(device)
                        await stop_task
                else:
                    power_task.cancel()
                    try:
                        await power_task
                    except asyncio.CancelledError:
                        pass
                    else:
                        powered = True
            finally:
                try:
                    if powered:
                        await device.power_off()
                finally:
                    connection.close()
        finally:
            if not stop_task.done():
                stop_task.cancel()
                with suppress(asyncio.CancelledError):
                    await stop_task

    task = controller.submit(serve)

    async def close() -> None:
        if not task.done():
            task.send(None)
        await task

    try:
        device = await task.receive()
    except BaseException as error:
        if not task.done():
            task.send(None)
        try:
            await task
        except BaseException as cleanup_error:
            if cleanup_error is not error:
                error.add_note(f"Bumble Host cleanup failed: {cleanup_error!r}")
        raise
    stack.push_async_callback(close)
    return BumbleHost(controller, device)
