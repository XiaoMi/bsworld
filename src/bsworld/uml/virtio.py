# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""A UML guest's Virtio Bluetooth and console, on BSUML's vhost-user backend."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from bscontroller.hci import H4Parser
from bsuml.vhost import VhostUserBackend

if TYPE_CHECKING:
    from bscontroller import HostConnection, HostPort

    from bsworld.runtime.pipe import LogCapture


# Device IDs and queue indices from the Virtio Bluetooth and console layouts.
_BLUETOOTH_ID = 40
_CONSOLE_ID = 3
_BT_TX, _BT_RX = 0, 1
_CONSOLE_RX, _CONSOLE_TX = 0, 1
# A primary Controller, with no vendor or Microsoft HCI extension.
_BT_CONFIG = bytes(5)
_HCI_INPUT_LIMIT_BYTES = 1 << 16


class GuestVirtio:
    """A Controller's Host link and the guest's log, as the guest's devices.

    Implements BSUML's GuestDevices. The guest's console output and its UML
    stdout both go to `log`; the log FIFO is drained while the guest runs.
    Packets from the Controller call `on_input`, so a waiting guest gets a
    turn at the current simulation time.
    """

    def __init__(
        self,
        state_dir: Path,
        name: str,
        port: HostPort,
        log: LogCapture,
        *,
        on_input: Callable[[], None],
        on_failure: Callable[[Exception], None],
    ) -> None:
        self._bluetooth = VhostUserBackend(state_dir / f"{name}.bt", config=_BT_CONFIG)
        self._console = VhostUserBackend(state_dir / f"{name}.con")
        self._port = port
        self._log = log
        self._on_input = on_input
        self._on_failure = on_failure
        # The guest's H4 stream, split into whole packets for the Controller.
        self._h4: H4Parser | None = None
        self._hci_input: deque[bytes] = deque()
        self._hci_input_bytes = 0
        self._hci_input_failed = False
        self._console_input = bytearray()
        self._connection: HostConnection | None = None

    @property
    def arguments(self) -> tuple[str, str]:
        return (
            f"virtio_uml.device={self._bluetooth.path.name}:{_BLUETOOTH_ID}",
            f"virtio_uml.device={self._console.path.name}:{_CONSOLE_ID}",
        )

    def listen(self) -> None:
        with ExitStack() as rollback:
            rollback.callback(self._bluetooth.close)
            self._bluetooth.listen()
            rollback.callback(self._console.close)
            self._console.listen()
            self._connection = self._port.attach(self)
            self._h4 = H4Parser(self._connection)
            rollback.pop_all()

    def close(self) -> None:
        with ExitStack() as cleanup:
            if self._connection is not None:
                cleanup.callback(self._connection.close)
                self._connection = None
                self._h4 = None
            cleanup.callback(self._bluetooth.close)
            cleanup.callback(self._console.close)

    @property
    def transport_read_fds(self) -> tuple[int, ...]:
        """Descriptors that need servicing during the guest's turn."""
        # Without draining, the guest blocks on a full log FIFO.
        log_fd = () if self._log.read_fd is None else (self._log.read_fd,)
        return (*self._bluetooth.read_fds, *self._console.read_fds, *log_fd)

    @property
    def read_fds(self) -> tuple[int, ...]:
        # The log watches its own FIFO in the event loop.
        return (*self._bluetooth.read_fds, *self._console.read_fds)

    @property
    def write_fds(self) -> tuple[int, ...]:
        return (*self._bluetooth.write_fds, *self._console.write_fds)

    @property
    def notification_fds(self) -> tuple[int, ...]:
        return tuple(
            fd
            for fd in (self._bluetooth.notification_fd, self._console.notification_fd)
            if fd is not None
        )

    @property
    def has_input(self) -> bool:
        return bool(self._hci_input or self._console_input)

    @property
    def has_notifications(self) -> bool:
        return self._bluetooth.has_notifications or self._console.has_notifications

    @property
    def notifications_pending(self) -> bool:
        return (
            self._bluetooth.notifications_pending or self._console.notifications_pending
        )

    def flush_notifications(self) -> None:
        """Send completions when the calendar can schedule the resulting IRQs."""
        self._bluetooth.flush_notifications()
        self._console.flush_notifications()

    def write_console(self, payload: bytes) -> None:
        self._console_input.extend(payload)

    def service(self, readable: Collection[int], writable: Collection[int]) -> None:
        """Service the transport and drain output from the guest."""
        if self._log.read_fd in readable:
            self._log.drain()
        bt_kicks = self._bluetooth.service(readable, writable)
        if _BT_TX in bt_kicks:
            self._drain_bluetooth()
        console_kicks = self._console.service(readable, writable)
        if _CONSOLE_TX in console_kicks:
            self._drain_console()

    def deliver_input(self) -> None:
        """Fill the waiting guest's posted receive buffers."""
        self._fill_bluetooth()
        self._fill_console()

    def on_packet(self, packet: bytes) -> None:
        """Queue a complete H4 packet from the Controller and wake the guest."""
        if self._hci_input_failed or self._connection is None:
            return
        if self._hci_input_bytes + len(packet) > _HCI_INPUT_LIMIT_BYTES:
            self._hci_input_failed = True
            self._on_failure(RuntimeError("UML guest is not draining HCI input"))
            return
        self._hci_input.append(packet)
        self._hci_input_bytes += len(packet)
        self._on_input()

    def _drain_bluetooth(self) -> None:
        while (buffer := self._bluetooth.pop(_BT_TX)) is not None:
            # The Controller handles each complete packet at once.
            assert self._h4 is not None
            self._h4.feed_data(buffer.read())
            self._bluetooth.complete(_BT_TX, buffer, 0)

    def _drain_console(self) -> None:
        self._log.drain()
        while (buffer := self._console.pop(_CONSOLE_TX)) is not None:
            self._log.record(buffer.read())
            # Linux hvc spins for this used-ring entry with interrupts disabled.
            self._console.complete(_CONSOLE_TX, buffer, 0, notify=False)

    def _fill_bluetooth(self) -> None:
        while self._hci_input and (buffer := self._bluetooth.pop(_BT_RX)) is not None:
            # The driver expects one whole H4 packet per receive descriptor.
            packet = self._hci_input.popleft()
            self._hci_input_bytes -= len(packet)
            length = buffer.write(packet)
            self._bluetooth.complete(_BT_RX, buffer, length)

    def _fill_console(self) -> None:
        while (
            self._console_input
            and (buffer := self._console.pop(_CONSOLE_RX)) is not None
        ):
            length = buffer.write(self._console_input[: buffer.capacity])
            if not length:
                raise ValueError("Virtio console has an empty input buffer")
            del self._console_input[:length]
            self._console.complete(_CONSOLE_RX, buffer, length)
