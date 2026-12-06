# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""One Host attachment on the Controller's loop."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bscontroller.hci.controller import Controller
    from bscontroller.hci.transport import TransportSink


@dataclass
class _ControllerOutput:
    on_packet: Callable[[bytes], None]


class HostConnection:
    """An H4 packet sink valid until this Host detaches.

    Use both directions on the Controller's loop. Commands reach the
    Controller immediately, including during a paused radio operation.
    Closing also drops Controller packets queued for this Host.
    """

    def __init__(self, port: HostPort, sink: TransportSink):
        self._port = port
        self._sink: TransportSink | None = sink

    def on_packet(self, packet: bytes) -> None:
        """Pass one complete H4 packet to the Controller."""
        if self._sink is None:
            raise RuntimeError('this Host connection is closed')
        self._port._controller.on_packet(bytes(packet))

    def _deliver(self, packet: bytes) -> None:
        if self._sink is not None:
            self._sink.on_packet(packet)

    def close(self) -> None:
        """Detach both directions. Repeated calls have no effect."""
        if self._sink is not None:
            self._sink = None
            self._port._controller.set_packet_sink(None)
            self._port._connection = None


class HostPort:
    """Attach one HCI Host at a time on the Controller's loop."""

    def __init__(self, controller: Controller):
        self._controller = controller
        self._connection: HostConnection | None = None
        self._closed = False

    def attach(self, sink: TransportSink) -> HostConnection:
        """Return the connection that sends packets and owns this attachment."""
        if self._closed:
            raise RuntimeError('this Host port is closed')
        if self._connection is not None:
            raise RuntimeError('this Controller already has a Host')
        connection = HostConnection(self, sink)
        self._controller.set_packet_sink(_ControllerOutput(connection._deliver))
        self._connection = connection
        return connection

    def _close(self) -> None:
        self._closed = True
        if self._connection is not None:
            self._connection.close()
