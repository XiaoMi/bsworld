# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""GATT traffic helpers for the Zephyr shell's vendor service."""

import asyncio

from tests.integration.uml.common import require_bumble

require_bumble()

from bumble.core import UUID  # noqa: E402
from bumble.device import Peer  # noqa: E402
from tests.integration.uml.zephyr.peer import TIMEOUT  # noqa: E402

_NOTIFICATION_UUID = UUID("12345678-1234-5678-2340-56789abcdef5")


async def _receive_notification(channel, device, connection, size: int) -> bytes:
    client = Peer(connection)
    assert await client.request_mtu(247) >= size + 3
    await client.discover_all()
    (characteristic,) = client.get_characteristics_by_uuid(_NOTIFICATION_UUID)
    notifications = asyncio.Queue()
    await client.subscribe(characteristic, notifications.put_nowait)
    channel.send(characteristic.handle)
    return await asyncio.wait_for(notifications.get(), TIMEOUT)


async def verify_notification(peer, connection, payload: bytes) -> None:
    """Subscribe from Bumble, notify from the shell, and compare the value."""
    notification = peer.bumble.submit(_receive_notification, connection, len(payload))
    handle = await notification.receive()
    await peer.shell.shell.run(f"gatt notify {handle:x} {payload.hex()}")
    assert await notification == payload
