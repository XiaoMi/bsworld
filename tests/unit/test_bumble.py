# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the Bumble Host adapter."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

import pytest

from bsworld.bumble import BumbleHost, open_bumble_host


class _FakeConnection:
    def __init__(self, events: list[str], port: _FakePort) -> None:
        self._events = events
        self._port = port
        self.closed = False

    def close(self) -> None:
        self.closed = True
        self._port.attached_host = None
        self._events.append("connection.close")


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


class _FakeController:
    def __init__(self, events: list[str], address: str = "F0:F1:F2:00:00:01") -> None:
        self.address = address
        self.port = _FakePort(events)
        self.submitted = []

    async def host_port(self):
        return self.port

    async def call(self, fn, *args):
        return await fn(*args)

    def submit(self, fn):
        self.submitted.append(fn)
        return fn("fake-channel")


def _install_fake_bumble(
    monkeypatch,
    events: list[str],
    *,
    set_sink_error: BaseException | None = None,
    power_on_error: BaseException | None = None,
    power_off_error: BaseException | None = None,
    on_power_on=None,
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
    controller = _FakeController(events, address="C0:FF:EE:00:00:01")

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

        def on_submit(channel, dev, tag):
            return (channel, dev.name, tag)

        assert host.submit(on_submit, "bg") == ("fake-channel", "peer-a", "bg")

    assert events == [
        "port.attach",
        "host.set_packet_sink",
        "device.power_on",
        "device.power_off",
        "connection.close",
    ]


async def test_open_bumble_host_passes_custom_address_and_config(monkeypatch) -> None:
    events: list[str] = []
    created = _install_fake_bumble(monkeypatch, events)
    controller = _FakeController(events)
    config = object()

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


async def test_open_bumble_host_closes_connection_when_power_on_fails(
    monkeypatch,
) -> None:
    events: list[str] = []
    _install_fake_bumble(
        monkeypatch, events, power_on_error=RuntimeError("power_on failed")
    )
    controller = _FakeController(events)

    async with AsyncExitStack() as stack:
        with pytest.raises(RuntimeError, match="power_on failed"):
            await open_bumble_host(stack, controller, "peer-fail")  # type: ignore[arg-type]

    assert controller.port.connection.closed is True
    assert events == [
        "port.attach",
        "host.set_packet_sink",
        "device.power_on",
        "connection.close",
    ]


async def test_open_bumble_host_closes_connection_even_when_power_off_fails(
    monkeypatch,
) -> None:
    events: list[str] = []
    _install_fake_bumble(
        monkeypatch, events, power_off_error=RuntimeError("power_off failed")
    )
    controller = _FakeController(events)

    with pytest.raises(RuntimeError, match="power_off failed"):
        async with AsyncExitStack() as stack:
            await open_bumble_host(stack, controller, "peer-err")  # type: ignore[arg-type]

    assert controller.port.connection.closed is True
    assert events == [
        "port.attach",
        "host.set_packet_sink",
        "device.power_on",
        "device.power_off",
        "connection.close",
    ]


async def test_open_bumble_host_closes_connection_when_set_packet_sink_fails(
    monkeypatch,
) -> None:
    events: list[str] = []
    _install_fake_bumble(
        monkeypatch, events, set_sink_error=RuntimeError("sink failed")
    )
    controller = _FakeController(events)

    async with AsyncExitStack() as stack:
        with pytest.raises(RuntimeError, match="sink failed"):
            await open_bumble_host(stack, controller, "peer-sink")  # type: ignore[arg-type]

    assert controller.port.connection.closed is True
    assert controller.port.attached_host is None
    assert events == [
        "port.attach",
        "host.set_packet_sink",
        "connection.close",
    ]


async def test_open_bumble_host_cleans_up_when_cancelled_during_power_on(
    monkeypatch,
) -> None:
    events: list[str] = []
    entered = asyncio.Event()

    async def stall() -> None:
        entered.set()
        await asyncio.Event().wait()

    _install_fake_bumble(monkeypatch, events, on_power_on=stall)
    controller = _FakeController(events)

    async with AsyncExitStack() as stack:
        task = asyncio.create_task(
            open_bumble_host(stack, controller, "peer-cancel")  # type: ignore[arg-type]
        )
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert controller.port.attached_host is None
    assert events == [
        "port.attach",
        "host.set_packet_sink",
        "device.power_on",
        "connection.close",
    ]

    # Same Controller can bind a new Host immediately afterwards.
    _install_fake_bumble(monkeypatch, events)
    async with AsyncExitStack() as stack:
        await open_bumble_host(stack, controller, "peer-retry")  # type: ignore[arg-type]
    assert controller.port.attached_host is None


async def test_open_bumble_host_cleans_up_when_cancelled_at_handoff_window(
    monkeypatch,
) -> None:
    """Cancel the caller right after power_on() completes, before handoff."""
    events: list[str] = []
    controller = _FakeController(events)
    opener_task: asyncio.Task[BumbleHost] | None = None

    async def cancel_caller_after_power_on() -> None:
        assert opener_task is not None
        # power_on() finishes normally while the caller task is cancelled before
        # it can register the AsyncExitStack teardown callback.
        opener_task.cancel()

    _install_fake_bumble(monkeypatch, events, on_power_on=cancel_caller_after_power_on)

    async with AsyncExitStack() as stack:
        opener_task = asyncio.create_task(
            open_bumble_host(stack, controller, "peer-handoff")  # type: ignore[arg-type]
        )
        with pytest.raises(asyncio.CancelledError):
            await opener_task

    assert controller.port.attached_host is None
    assert events == [
        "port.attach",
        "host.set_packet_sink",
        "device.power_on",
        "device.power_off",
        "connection.close",
    ]

    # Same Controller accepts a subsequent Host binding cleanly.
    events.clear()
    _install_fake_bumble(monkeypatch, events)
    async with AsyncExitStack() as stack:
        host = await open_bumble_host(stack, controller, "peer-retry")  # type: ignore[arg-type]
        assert isinstance(host, BumbleHost)
    assert events == [
        "port.attach",
        "host.set_packet_sink",
        "device.power_on",
        "device.power_off",
        "connection.close",
    ]
