# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the Bumble Host adapter, including cross-thread cancellation."""

from __future__ import annotations

import asyncio
import threading
from contextlib import AsyncExitStack
from functools import partial
from queue import Empty, SimpleQueue
from typing import Any

import pytest
from bscontroller.runtime.remote import RemoteCalls

from bsworld.bumble import BumbleHost, open_bumble_host
from bsworld.remote import submit


class _FakeConnection:
    def __init__(self, events: list[str], port: _FakePort) -> None:
        self._events = events
        self._port = port
        self.closed = threading.Event()

    def close(self) -> None:
        self._port.attached_host = None
        self._events.append("connection.close")
        self.closed.set()


class _FakePort:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.attached_host = None
        self.connection = _FakeConnection(events, self)

    def attach(self, host):
        if self.attached_host is not None:
            raise RuntimeError("this Controller already has a Host")
        self.attached_host = host
        self.connection = _FakeConnection(self._events, self)
        self._events.append("port.attach")
        return self.connection


class _TwoThreadController:
    """Two-thread controller using real RemoteCalls and a manually-pumped inbox.

    Mirrors ``RadioController.call()`` / ``post()`` / ``submit()`` with a real
    second event loop so tests can control inbox delivery relative to
    ``Device.power_on()`` without running a native PHY.
    """

    def __init__(
        self,
        events: list[str],
        *,
        address: str = "F0:F1:F2:00:00:01",
        auto_pump: bool = True,
    ) -> None:
        self.address = address
        self.port = _FakePort(events)
        self._inbox: SimpleQueue[tuple[Any, tuple[Any, ...]]] = SimpleQueue()
        self._calls = RemoteCalls(self.post)
        self._auto_pump = auto_pump
        self._posted = threading.Event()
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        assert self._ready.wait(5)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            loop.close()

    def _drain_inbox(self) -> None:
        while True:
            try:
                fn, args = self._inbox.get_nowait()
            except Empty:
                return
            fn(*args)

    def pump(self) -> None:
        assert self._loop is not None
        done = threading.Event()

        def run() -> None:
            self._drain_inbox()
            done.set()

        self._loop.call_soon_threadsafe(run)
        assert done.wait(5)

    def set_auto_pump(self, enabled: bool) -> None:
        self._auto_pump = enabled
        if enabled:
            self.pump()

    def post(self, function, *args) -> None:
        self._inbox.put((function, args))
        if self._auto_pump and self._loop is not None:
            self._loop.call_soon_threadsafe(self._drain_inbox)
        else:
            self._posted.set()

    async def wait_for_post(self) -> None:
        """Wait for the next manual delivery without draining the inbox."""
        assert await asyncio.to_thread(self._posted.wait, 5)
        self._posted.clear()

    def _worker_call(self, function, *args) -> asyncio.Future[Any]:
        return asyncio.wrap_future(self._calls.start(partial(function, *args)))

    async def call(self, function, *args) -> Any:
        return await self._worker_call(function, *args)

    def submit(self, function, *args):
        worker = type("_Worker", (), {"call": self._worker_call, "post": self.post})()
        return submit(worker, function, *args)  # type: ignore[arg-type]

    async def host_port(self) -> _FakePort:
        assert asyncio.get_running_loop() is self._loop
        return self.port

    def close(self) -> None:
        assert self._loop is not None
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)


def _install_fake_bumble(
    monkeypatch,
    events: list[str],
    *,
    set_sink_error: BaseException | None = None,
    power_on_error: BaseException | None = None,
    power_off_error: BaseException | None = None,
    on_power_on=None,
    on_power_off=None,
):
    import bumble.device
    import bumble.hci
    import bumble.host

    created: dict[str, object] = {}

    class FakeHost:
        def __init__(self) -> None:
            self.sink = None

        def set_packet_sink(self, sink) -> None:
            events.append("host.set_packet_sink")
            if set_sink_error is not None:
                raise set_sink_error
            self.sink = sink

    class FakeDevice:
        def __init__(self, *, name, address, config, host) -> None:
            self.name = name
            self.address = address
            self.config = config
            self.host = host
            created["device"] = self

        async def power_on(self) -> None:
            events.append("device.power_on")
            if on_power_on is not None:
                await on_power_on()
            if power_on_error is not None:
                raise power_on_error

        async def power_off(self) -> None:
            events.append("device.power_off")
            if on_power_off is not None:
                await on_power_off()
            if power_off_error is not None:
                raise power_off_error

    monkeypatch.setattr(bumble.host, "Host", FakeHost)
    monkeypatch.setattr(bumble.device, "Device", FakeDevice)
    monkeypatch.setattr(bumble.hci, "Address", lambda value: f"ADDR:{value}")
    return created


async def test_open_bumble_host_uses_default_address_and_tears_down_in_order(
    monkeypatch,
) -> None:
    events: list[str] = []
    created = _install_fake_bumble(monkeypatch, events)
    controller = _TwoThreadController(events, address="C0:FF:EE:00:00:01")
    try:
        async with AsyncExitStack() as stack:
            host = await open_bumble_host(stack, controller, "peer-a")  # type: ignore[arg-type]
            assert isinstance(host, BumbleHost)
            device = created["device"]
            assert device.name == "peer-a"  # type: ignore[attr-defined]
            assert device.address == "ADDR:C0:FF:EE:00:00:01"  # type: ignore[attr-defined]
            assert device.config is None  # type: ignore[attr-defined]
            assert controller.port.attached_host is device.host  # type: ignore[attr-defined]
            assert device.host.sink is controller.port.connection  # type: ignore[attr-defined]

            async def echo(dev, suffix):
                return f"{dev.name}:{suffix}"

            assert await host.call(echo, "ok") == "peer-a:ok"

            async def bg(channel, dev, tag):
                channel.send((dev.name, tag))
                return "done"

            task = host.submit(bg, "bg")
            assert await task.receive() == ("peer-a", "bg")
            assert await task == "done"

        assert events == [
            "port.attach",
            "host.set_packet_sink",
            "device.power_on",
            "device.power_off",
            "connection.close",
        ]
    finally:
        controller.close()


async def test_open_bumble_host_passes_custom_address_and_config(monkeypatch) -> None:
    events: list[str] = []
    created = _install_fake_bumble(monkeypatch, events)
    controller = _TwoThreadController(events)
    config = object()
    try:
        async with AsyncExitStack() as stack:
            await open_bumble_host(
                stack,
                controller,  # type: ignore[arg-type]
                "peer-b",
                address="AA:BB:CC:DD:EE:FF",
                config=config,  # type: ignore[arg-type]
            )
            device = created["device"]
            assert device.address == "ADDR:AA:BB:CC:DD:EE:FF"  # type: ignore[attr-defined]
            assert device.config is config  # type: ignore[attr-defined]
    finally:
        controller.close()


async def test_open_bumble_host_closes_connection_when_set_packet_sink_fails(
    monkeypatch,
) -> None:
    events: list[str] = []
    _install_fake_bumble(
        monkeypatch, events, set_sink_error=RuntimeError("sink failed")
    )
    controller = _TwoThreadController(events)
    try:
        async with AsyncExitStack() as stack:
            with pytest.raises(RuntimeError, match="sink failed"):
                await open_bumble_host(stack, controller, "peer-sink")  # type: ignore[arg-type]

        assert controller.port.connection.closed.is_set()
        assert controller.port.attached_host is None
        assert events == [
            "port.attach",
            "host.set_packet_sink",
            "connection.close",
        ]
    finally:
        controller.close()


async def test_open_bumble_host_closes_connection_when_power_on_fails(
    monkeypatch,
) -> None:
    events: list[str] = []
    _install_fake_bumble(
        monkeypatch, events, power_on_error=RuntimeError("power_on failed")
    )
    controller = _TwoThreadController(events)
    try:
        async with AsyncExitStack() as stack:
            with pytest.raises(RuntimeError, match="power_on failed"):
                await open_bumble_host(stack, controller, "peer-fail")  # type: ignore[arg-type]

        assert controller.port.connection.closed.is_set()
        assert controller.port.attached_host is None
        assert events == [
            "port.attach",
            "host.set_packet_sink",
            "device.power_on",
            "connection.close",
        ]
    finally:
        controller.close()


async def test_open_bumble_host_closes_connection_even_when_power_off_fails(
    monkeypatch,
) -> None:
    events: list[str] = []
    _install_fake_bumble(
        monkeypatch, events, power_off_error=RuntimeError("power_off failed")
    )
    controller = _TwoThreadController(events)
    try:
        with pytest.raises(RuntimeError, match="power_off failed"):
            async with AsyncExitStack() as stack:
                await open_bumble_host(stack, controller, "peer-err")  # type: ignore[arg-type]

        assert controller.port.connection.closed.is_set()
        assert controller.port.attached_host is None
        assert events == [
            "port.attach",
            "host.set_packet_sink",
            "device.power_on",
            "device.power_off",
            "connection.close",
        ]
    finally:
        controller.close()


async def test_cross_thread_cancel_before_start_and_during_power_on_allows_retry(
    monkeypatch,
) -> None:
    events: list[str] = []
    controller = _TwoThreadController(events, auto_pump=False)
    try:
        # 1. Cancelled before the Controller inbox even starts serve().
        _install_fake_bumble(monkeypatch, events)
        async with AsyncExitStack() as stack:
            task = asyncio.create_task(
                open_bumble_host(stack, controller, "peer-unstarted")  # type: ignore[arg-type]
            )
            await controller.wait_for_post()
            task.cancel()
            await controller.wait_for_post()
            controller.pump()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert controller.port.attached_host is None
        assert events == []

        # 2. Cancelled while power_on() is pending; stop arrives before power_on ends.
        power_on_entered = threading.Event()

        async def stall_power_on() -> None:
            power_on_entered.set()
            await asyncio.Event().wait()

        _install_fake_bumble(monkeypatch, events, on_power_on=stall_power_on)
        async with AsyncExitStack() as stack:
            task = asyncio.create_task(
                open_bumble_host(stack, controller, "peer-mid")  # type: ignore[arg-type]
            )
            await controller.wait_for_post()
            controller.pump()
            assert await asyncio.to_thread(power_on_entered.wait, 5)
            task.cancel()
            await controller.wait_for_post()
            controller.pump()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert controller.port.attached_host is None
        assert events == [
            "port.attach",
            "host.set_packet_sink",
            "device.power_on",
            "connection.close",
        ]

        # Same Controller immediately accepts a new Host.
        events.clear()
        _install_fake_bumble(monkeypatch, events)
        controller.set_auto_pump(True)
        async with AsyncExitStack() as stack:
            await open_bumble_host(stack, controller, "peer-retry")  # type: ignore[arg-type]
        assert controller.port.attached_host is None
    finally:
        controller.close()


@pytest.mark.parametrize("finish_power_on", [False, True])
async def test_repeated_cancel_joins_power_on_before_detaching(
    monkeypatch, finish_power_on
) -> None:
    events: list[str] = []
    controller = _TwoThreadController(events, auto_pump=False)
    started = threading.Event()

    async def power_on() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if not finish_power_on:
                raise
        finally:
            events.append("power_on finished")

    _install_fake_bumble(monkeypatch, events, on_power_on=power_on)
    try:
        async with AsyncExitStack() as stack:
            opener = asyncio.create_task(
                open_bumble_host(stack, controller, "peer")  # type: ignore[arg-type]
            )
            await controller.wait_for_post()
            controller.pump()
            assert await asyncio.to_thread(started.wait, 5)

            # Cancel again while the caller waits for the remote stop to finish.
            opener.cancel()
            await controller.wait_for_post()
            opener.cancel()
            await controller.wait_for_post()
            controller.pump()
            with pytest.raises(asyncio.CancelledError):
                await opener
            assert await asyncio.to_thread(controller.port.connection.closed.wait, 5)
            shutdown = ["power_on finished"]
            if finish_power_on:
                shutdown.append("device.power_off")
            assert events[3:] == [*shutdown, "connection.close"]
    finally:
        controller.close()


async def test_cross_thread_cancel_before_inbox_reads_still_releases_port(
    monkeypatch,
) -> None:
    """Reproduce R1: caller cancels, power_on finishes first, inbox drains last.

    Must run power_off + connection.close on the Controller thread and allow
    immediate re-attachment on the same Controller in 3/3 attempts.
    """
    events: list[str] = []
    controller = _TwoThreadController(events, auto_pump=False)
    try:
        for attempt in range(3):
            events.clear()
            power_on_entered = threading.Event()
            power_on_done = threading.Event()
            power_off_thread: list[int] = []
            release_power_on: asyncio.Event | None = None

            async def controlled_power_on() -> None:
                nonlocal release_power_on
                release_power_on = asyncio.Event()
                power_on_entered.set()
                await release_power_on.wait()
                power_on_done.set()

            async def record_power_off() -> None:
                power_off_thread.append(threading.get_ident())

            _install_fake_bumble(
                monkeypatch,
                events,
                on_power_on=controlled_power_on,
                on_power_off=record_power_off,
            )

            async with AsyncExitStack() as stack:
                opener = asyncio.create_task(
                    open_bumble_host(stack, controller, f"race-{attempt}")  # type: ignore[arg-type]
                )
                await controller.wait_for_post()
                # Pump 1: start serve() on Controller thread; it blocks in power_on().
                controller.pump()
                assert await asyncio.to_thread(power_on_entered.wait, 5)

                # Cancel the caller while inbox pumping is paused.
                opener.cancel()
                await controller.wait_for_post()

                # Let power_on() finish BEFORE the inbox delivers the stop/cancel!
                assert controller._loop is not None and release_power_on is not None
                controller._loop.call_soon_threadsafe(release_power_on.set)
                assert await asyncio.to_thread(power_on_done.wait, 5)

                # Now drain the Controller inbox so cleanup runs on Controller thread.
                controller.pump()
                with pytest.raises(asyncio.CancelledError):
                    await opener

            assert controller.port.attached_host is None
            assert power_off_thread == [controller._thread.ident]
            assert events == [
                "port.attach",
                "host.set_packet_sink",
                "device.power_on",
                "device.power_off",
                "connection.close",
            ]

            # Immediately re-bind a new Host on the SAME Controller.
            events.clear()
            _install_fake_bumble(monkeypatch, events)
            controller.set_auto_pump(True)
            async with AsyncExitStack() as stack:
                host = await open_bumble_host(stack, controller, f"ok-{attempt}")  # type: ignore[arg-type]
                assert isinstance(host, BumbleHost)
            controller.set_auto_pump(False)
            assert controller.port.attached_host is None
    finally:
        controller.close()
