# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Coroutines on a Controller's loop that exchange messages with ``main()``.

``submit()`` builds them on the Controller's ``call()`` and ``post()``. A
message toward the Controller waits in its inbox until the Controller next
reads it; a message toward ``main()`` arrives at once.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator
from typing import TYPE_CHECKING, Any, Generic, TypeVar

if TYPE_CHECKING:
    from bscontroller import RadioController

T = TypeVar("T")

__all__ = ["Channel", "RemoteTask", "submit"]

_END_OF_MESSAGES = object()


class Channel:
    """One end of a message channel between loops in two threads.

    Call ``send()`` and ``receive()`` from this end's loop. ``send()`` never
    blocks; ``receive()`` waits for the next message from the other end.
    """

    def __init__(
        self,
        inbox: asyncio.Queue[Any],
        post: Callable[..., None],
        peer_inbox: asyncio.Queue[Any],
    ):
        self._inbox = inbox
        self._post = post
        self._peer_inbox = peer_inbox

    def send(self, message: Any) -> None:
        self._post(self._peer_inbox.put_nowait, message)

    async def receive(self) -> Any:
        return await self._inbox.get()


class RemoteTask(Generic[T]):
    """A coroutine on a Controller's loop, seen from the loop that started it.

    Await it for the coroutine's result or exception. ``send()`` and
    ``receive()`` exchange messages with the ``Channel`` the coroutine got.
    Cancelling the awaiting task, or calling ``cancel()``, cancels the
    coroutine. If the Controller stops first, awaiting raises ``RuntimeError``.
    """

    def __init__(
        self, call: asyncio.Future[T], channel: Channel, inbox: asyncio.Queue[Any]
    ):
        self._call = call
        self._channel = channel
        self._inbox = inbox
        call.add_done_callback(lambda _: inbox.put_nowait(_END_OF_MESSAGES))

    def __await__(self) -> Generator[Any, None, T]:
        return self._call.__await__()

    def done(self) -> bool:
        return self._call.done()

    def cancel(self) -> None:
        self._call.cancel()

    def send(self, message: Any) -> None:
        """Queue a message for the coroutine's ``channel.receive()``."""
        self._channel.send(message)

    async def receive(self) -> Any:
        """Wait for the coroutine's next ``channel.send()``.

        If the coroutine ends first, raise its exception, or ``RuntimeError``
        when it returned without sending.
        """
        message = await self._channel.receive()
        if message is not _END_OF_MESSAGES:
            return message
        self._inbox.put_nowait(message)
        await self
        raise RuntimeError("the remote task ended without sending a message")


def submit(
    controller: RadioController, function: Callable[..., Awaitable[T]], *args: Any
) -> RemoteTask[T]:
    """Run ``function(channel, *args)`` on ``controller``'s loop.

    Call it from another thread's running loop. ``channel`` is the
    coroutine's end of the returned task's message channel. The coroutine
    starts when the Controller next reads its inbox.
    """
    caller = asyncio.get_running_loop()
    caller_inbox: asyncio.Queue[Any] = asyncio.Queue()
    remote_inbox: asyncio.Queue[Any] = asyncio.Queue()
    remote = Channel(remote_inbox, caller.call_soon_threadsafe, caller_inbox)
    return RemoteTask(
        controller.call(function, remote, *args),
        Channel(caller_inbox, controller.post, remote_inbox),
        caller_inbox,
    )
