# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Coroutines that one thread runs on another thread's loop."""

import asyncio
import threading

import pytest

from bscontroller.runtime.remote import RemoteCalls


@pytest.fixture
def remote_loop():
    """A loop in another thread, standing in for a Controller's loop."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever)
    thread.start()
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


@pytest.mark.asyncio
async def test_remote_call_runs_on_its_loop_and_returns_its_result(remote_loop):
    calls = RemoteCalls(remote_loop.call_soon_threadsafe)

    async def where():
        return threading.current_thread()

    async def fail():
        raise ValueError('the Host failed')

    thread = await asyncio.wait_for(asyncio.wrap_future(calls.start(where)), 5)
    assert thread is not threading.current_thread()
    with pytest.raises(ValueError, match='the Host failed'):
        await asyncio.wait_for(asyncio.wrap_future(calls.start(fail)), 5)


@pytest.mark.asyncio
async def test_cancelling_a_remote_call_cancels_its_coroutine(remote_loop):
    calls = RemoteCalls(remote_loop.call_soon_threadsafe)
    started, cancelled = threading.Event(), threading.Event()

    async def wait_forever():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    future = calls.start(wait_forever)
    assert await asyncio.to_thread(started.wait, 5)
    future.cancel()
    assert await asyncio.to_thread(cancelled.wait, 5)


@pytest.mark.asyncio
async def test_stop_fails_pending_calls_even_before_they_start():
    """A stopped loop never runs its queued calls, and accepts no new ones."""
    inbox = []
    calls = RemoteCalls(lambda function, *args: inbox.append((function, args)))
    called = []

    async def record():
        called.append(True)

    future = calls.start(record)
    reason = RuntimeError('Controller iut stopped')
    calls.stop(reason)
    with pytest.raises(RuntimeError, match='the Controller stopped') as failure:
        await asyncio.wrap_future(future)
    assert failure.value.__cause__ is reason
    # The queued start finds the call failed and does not run it.
    for function, args in inbox:
        function(*args)
    await asyncio.sleep(0)
    assert called == []
    with pytest.raises(RuntimeError, match='the Controller stopped'):
        calls.start(record)
