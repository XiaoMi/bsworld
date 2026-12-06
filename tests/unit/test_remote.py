# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Remote tasks between ``main()`` and a Controller's loop in another thread."""

from __future__ import annotations

import asyncio
import threading

import pytest

from bsworld.remote import submit


class ThreadController:
    """``call()`` and ``post()`` of a Controller, on a loop in another thread."""

    def __init__(self, loop):
        self.loop = loop

    def post(self, function, *args):
        self.loop.call_soon_threadsafe(function, *args)

    def call(self, function, *args):
        async def run():
            return await function(*args)

        return asyncio.wrap_future(asyncio.run_coroutine_threadsafe(run(), self.loop))


@pytest.fixture
def controller():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever)
    thread.start()
    try:
        yield ThreadController(loop)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


async def test_remote_task_runs_on_its_loop_and_exchanges_messages(controller):
    async def echo(channel):
        channel.send((await channel.receive(), threading.current_thread()))
        return "done"

    task = submit(controller, echo)
    task.send("ping")
    message, thread = await asyncio.wait_for(task.receive(), 5)
    assert message == "ping" and thread is not threading.current_thread()
    assert await asyncio.wait_for(task, 5) == "done"


async def test_receive_after_the_coroutine_ends(controller):
    """``receive()`` still returns a queued message, then reports the end."""

    async def send_and_return(channel):
        channel.send("last")

    async def fail(channel):
        raise ValueError("the Host failed")

    task = submit(controller, send_and_return)
    await asyncio.wait_for(task, 5)
    assert await task.receive() == "last"
    with pytest.raises(RuntimeError, match="without sending"):
        await task.receive()
    with pytest.raises(ValueError, match="the Host failed"):
        await asyncio.wait_for(submit(controller, fail).receive(), 5)


async def test_cancelled_receive_leaves_the_message_queued(controller):
    async def wait(channel):
        await channel.receive()

    task = submit(controller, wait)
    receiving = asyncio.ensure_future(task.receive())
    await asyncio.sleep(0)
    # Deliver a remote send and cancel the waiter during the same loop turn.
    loop = asyncio.get_running_loop()
    loop.call_soon(task._channel._inbox.put_nowait, "message")
    loop.call_soon(receiving.cancel)
    with pytest.raises(asyncio.CancelledError):
        await receiving
    assert await task.receive() == "message"
    task.cancel()


async def test_cancelling_a_remote_task_cancels_its_coroutine(controller):
    cancelled = threading.Event()

    async def wait_forever(channel):
        channel.send("started")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = submit(controller, wait_forever)
    assert await asyncio.wait_for(task.receive(), 5) == "started"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(cancelled.wait, 5)
