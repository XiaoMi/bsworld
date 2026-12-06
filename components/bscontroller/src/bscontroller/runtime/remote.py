# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Coroutines that run on a Controller's loop for a caller in another thread.

Built on ``concurrent.futures.Future``. Starting and cancelling a call go
through the Controller's ``post()`` inbox, which it reads once per inbox poll
period, in posting order.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, InvalidStateError
from contextlib import suppress
from threading import Lock
from typing import Any, TypeVar

T = TypeVar('T')

__all__ = ['RemoteCalls']


Post = Callable[..., None]
"""Queue ``function(*args)`` for another thread's loop, as ``post(function, *args)``."""


class RemoteCalls:
    """The coroutines started on one loop through that loop's ``post``.

    Each call's future completes with the coroutine's result or exception.
    Cancelling the future cancels the coroutine. ``stop()`` fails the calls
    still pending, including those not started yet, with ``RuntimeError``
    from the given reason; later ``start()`` calls raise it at once.
    Thread-safe.
    """

    def __init__(self, post: Post):
        self._post = post
        self._lock = Lock()
        self._pending: set[Future[Any]] = set()
        self._stopped: BaseException | None = None

    def start(self, function: Callable[[], Awaitable[T]]) -> Future[T]:
        """Run ``await function()`` on the loop, from another thread."""
        with self._lock:
            if self._stopped is not None:
                raise RuntimeError('the Controller stopped') from self._stopped
            future = _start(self._post, function, self._stop_reason)
            self._pending.add(future)
        future.add_done_callback(self._finished)
        return future

    def stop(self, reason: BaseException) -> None:
        """Fail the pending calls with ``reason``; keep the first reason."""
        with self._lock:
            if self._stopped is None:
                self._stopped = reason
            pending, self._pending = self._pending, set()
        for future in pending:
            error = RuntimeError('the Controller stopped')
            error.__cause__ = reason
            with suppress(InvalidStateError):
                future.set_exception(error)

    def _stop_reason(self) -> BaseException | None:
        return self._stopped

    def _finished(self, future: Future[Any]) -> None:
        with self._lock:
            self._pending.discard(future)


def _start(
    post: Post,
    function: Callable[[], Awaitable[T]],
    stop_reason: Callable[[], BaseException | None],
) -> Future[T]:
    """Run ``await function()`` on another loop, through its ``post``.

    ``function`` itself is called on that loop, so it may create and use
    objects that belong to it.
    """
    future: Future[T] = Future()

    async def run() -> T:
        return await function()

    # The future stays pending until the task ends so either side can cancel it.
    def start() -> None:
        if future.done():
            return
        task = asyncio.ensure_future(run())

        def finished(task: asyncio.Task[T]) -> None:
            if task.cancelled():
                future.cancel()
                return
            error = task.exception()
            try:
                if error is None:
                    future.set_result(task.result())
                else:
                    future.set_exception(error)
            except InvalidStateError:
                if error is not None:
                    task.get_loop().call_exception_handler(
                        {
                            'message': 'Remote call failed during shutdown',
                            'exception': error,
                        }
                    )

        task.add_done_callback(finished)

        def cancelled(_: Future[T]) -> None:
            if (future.cancelled() or stop_reason() is not None) and not task.done():
                with suppress(RuntimeError):  # The owner is already shutting down.
                    post(task.cancel)

        future.add_done_callback(cancelled)

    post(start)
    return future
