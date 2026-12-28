# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for GuestVirtio's H4 framing, console buffering, and lifecycle."""

from __future__ import annotations

import select
import socket
import struct
from collections import deque
from contextlib import ExitStack
from pathlib import Path

import pytest

from bsworld.uml.virtio import GuestVirtio

_HEADER = struct.Struct("=III")
_ACK = struct.pack("=Q", 0)


class _FakeLog:
    def __init__(self, read_fd: int | None = 100) -> None:
        self.read_fd = read_fd
        self.drains = 0
        self.recorded: list[bytes] = []

    def drain(self) -> None:
        self.drains += 1

    def record(self, chunk: bytes) -> None:
        self.recorded.append(chunk)


class _FakeConnection:
    def __init__(self) -> None:
        self.packets: list[bytes] = []
        self.closed = False

    def on_packet(self, packet: bytes) -> None:
        self.packets.append(packet)

    def close(self) -> None:
        self.closed = True


class _FakePort:
    def __init__(self, *, fail_attach: Exception | None = None) -> None:
        self.fail_attach = fail_attach
        self.attached = None
        self.connection = _FakeConnection()

    def attach(self, sink):
        if self.fail_attach is not None:
            raise self.fail_attach
        self.attached = sink
        return self.connection


class _FakeBuffer:
    def __init__(
        self,
        *,
        data: bytes = b"",
        capacity: int = 0,
        writable: bool = False,
    ) -> None:
        self._data = data
        self.capacity = capacity
        self._writable = writable
        self.written = bytearray()

    def read(self) -> bytes:
        if self._writable:
            raise ValueError("cannot read a writable buffer")
        return self._data

    def write(self, data: bytes | bytearray) -> int:
        if not self._writable or len(data) > self.capacity:
            raise ValueError("data does not fit in buffer")
        self.written[:] = data
        return len(data)


class _FakeVhost:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.read_fds: tuple[int, ...] = ()
        self.write_fds: tuple[int, ...] = ()
        self.notification_fd: int | None = None
        self.has_notifications = False
        self.notifications_pending = False
        self.queues: dict[int, deque[_FakeBuffer]] = {0: deque(), 1: deque()}
        self.completed: list[tuple[int, _FakeBuffer, int, bool]] = []
        self.kicks: tuple[int, ...] = ()
        self.closed = False
        self.flushed = 0

    def listen(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def service(self, readable, writable=()) -> tuple[int, ...]:
        return self.kicks

    def pop(self, index: int) -> _FakeBuffer | None:
        queue = self.queues[index]
        return queue.popleft() if queue else None

    def complete(
        self, index: int, buffer: _FakeBuffer, length: int, *, notify: bool = True
    ) -> None:
        self.completed.append((index, buffer, length, notify))
        if notify:
            self.has_notifications = True

    def flush_notifications(self) -> None:
        self.flushed += 1
        self.has_notifications = False


def _make_fake_virtio(tmp_path: Path):
    port = _FakePort()
    log = _FakeLog(read_fd=42)
    inputs: list[int] = []
    failures: list[Exception] = []
    virtio = GuestVirtio(
        tmp_path,
        "guest",
        port,  # type: ignore[arg-type]
        log,  # type: ignore[arg-type]
        on_input=lambda: inputs.append(1),
        on_failure=failures.append,
    )
    bt = _FakeVhost(tmp_path / "guest.bt")
    con = _FakeVhost(tmp_path / "guest.con")
    virtio._bluetooth = bt  # type: ignore[assignment]
    virtio._console = con  # type: ignore[assignment]
    virtio.listen()
    return virtio, bt, con, port, log, inputs, failures


def test_h4_tx_reassembles_fragmented_and_back_to_back_packets(tmp_path: Path) -> None:
    virtio, bt, _, port, _, _, _ = _make_fake_virtio(tmp_path)
    # HCI Reset command (0x01, opcode 0x0C03, len 0) split across two buffers,
    # followed by two back-to-back HCI commands in one buffer.
    reset = b"\x01\x03\x0c\x00"
    read_ver = b"\x01\x01\x10\x00"
    bt.queues[0].append(_FakeBuffer(data=reset[:2]))
    bt.queues[0].append(_FakeBuffer(data=reset[2:] + read_ver + reset))
    bt.kicks = (0,)

    virtio.service(readable=(), writable=())

    assert port.connection.packets == [reset, read_ver, reset]
    assert [(idx, length, notify) for idx, _, length, notify in bt.completed] == [
        (0, 0, True),
        (0, 0, True),
    ]


def test_hci_input_limit_reports_overflow_once_and_delivers_whole_packets(
    tmp_path: Path,
) -> None:
    virtio, bt, _, _, _, inputs, failures = _make_fake_virtio(tmp_path)
    # Fill exactly to the 64 KiB cap (65536 bytes).
    first = b"\x04\x0e\x04\x01\x03\x0c\x00"
    filler = b"\x04" + bytes(65536 - len(first) - 1)
    virtio.on_packet(first)
    virtio.on_packet(filler)
    assert len(inputs) == 2
    assert failures == []
    assert virtio.has_input

    # Exceeding the limit reports failure once and drops subsequent packets.
    virtio.on_packet(b"\x04\x0e\x00")
    virtio.on_packet(b"\x04\x0e\x00")
    assert len(failures) == 1
    assert isinstance(failures[0], RuntimeError)
    assert "not draining HCI input" in str(failures[0])
    assert len(inputs) == 2

    # Deliver queued packets into RX buffers.
    rx1 = _FakeBuffer(capacity=len(first), writable=True)
    rx2 = _FakeBuffer(capacity=len(filler), writable=True)
    bt.queues[1].extend([rx1, rx2])
    virtio.deliver_input()

    assert bytes(rx1.written) == first
    assert bytes(rx2.written) == filler
    assert not virtio.has_input
    assert [(idx, length, notify) for idx, _, length, notify in bt.completed] == [
        (1, len(first), True),
        (1, len(filler), True),
    ]


def test_console_input_chunks_across_short_buffers_and_rejects_zero_capacity(
    tmp_path: Path,
) -> None:
    virtio, _, con, _, _, _, _ = _make_fake_virtio(tmp_path)
    virtio.write_console(b"abcdefg")
    assert virtio.has_input

    buf1 = _FakeBuffer(capacity=3, writable=True)
    buf2 = _FakeBuffer(capacity=2, writable=True)
    con.queues[0].extend([buf1, buf2])
    virtio.deliver_input()

    assert bytes(buf1.written) == b"abc"
    assert bytes(buf2.written) == b"de"
    assert virtio.has_input
    assert [(idx, length, notify) for idx, _, length, notify in con.completed] == [
        (0, 3, True),
        (0, 2, True),
    ]

    # A zero-capacity RX descriptor must fail explicitly without consuming input.
    con.queues[0].append(_FakeBuffer(capacity=0, writable=True))
    with pytest.raises(ValueError, match="empty input buffer"):
        virtio.deliver_input()

    buf3 = _FakeBuffer(capacity=4, writable=True)
    con.queues[0].append(buf3)
    virtio.deliver_input()
    assert bytes(buf3.written) == b"fg"
    assert not virtio.has_input


def test_console_tx_drains_log_and_completes_without_notify(tmp_path: Path) -> None:
    virtio, _, con, _, log, _, _ = _make_fake_virtio(tmp_path)
    con.queues[1].append(_FakeBuffer(data=b"booting\n"))
    con.kicks = (1,)

    virtio.service(readable=(log.read_fd,), writable=())

    assert log.drains == 2
    assert log.recorded == [b"booting\n"]
    assert [(idx, length, notify) for idx, _, length, notify in con.completed] == [
        (1, 0, False),
    ]
    assert not virtio.has_notifications


def test_listen_rolls_back_first_device_when_second_device_fails(
    tmp_path: Path, monkeypatch
) -> None:
    port = _FakePort()
    log = _FakeLog(read_fd=None)
    virtio = GuestVirtio(
        tmp_path,
        "rollback",
        port,  # type: ignore[arg-type]
        log,  # type: ignore[arg-type]
        on_input=lambda: None,
        on_failure=lambda exc: None,
    )
    monkeypatch.setattr(
        virtio._console,
        "listen",
        lambda: (_ for _ in ()).throw(OSError("bind failed")),
    )

    with pytest.raises(OSError, match="bind failed"):
        virtio.listen()

    assert not (tmp_path / "rollback.bt").exists()
    assert not (tmp_path / "rollback.con").exists()
    assert virtio.read_fds == ()
    assert port.attached is None


def test_listen_rolls_back_both_devices_when_port_attach_fails(tmp_path: Path) -> None:
    port = _FakePort(fail_attach=RuntimeError("attach failed"))
    log = _FakeLog(read_fd=None)
    virtio = GuestVirtio(
        tmp_path,
        "attach-fail",
        port,  # type: ignore[arg-type]
        log,  # type: ignore[arg-type]
        on_input=lambda: None,
        on_failure=lambda exc: None,
    )

    with pytest.raises(RuntimeError, match="attach failed"):
        virtio.listen()

    assert not (tmp_path / "attach-fail.bt").exists()
    assert not (tmp_path / "attach-fail.con").exists()
    assert virtio.read_fds == ()


def test_fd_sets_track_live_vhost_and_log_state(tmp_path: Path) -> None:
    port = _FakePort()
    log = _FakeLog(read_fd=99)
    virtio = GuestVirtio(
        tmp_path,
        "fds",
        port,  # type: ignore[arg-type]
        log,  # type: ignore[arg-type]
        on_input=lambda: None,
        on_failure=lambda exc: None,
    )
    assert virtio.read_fds == ()
    assert virtio.write_fds == ()
    assert virtio.notification_fds == ()
    assert virtio.transport_read_fds == (99,)

    virtio.listen()
    with ExitStack() as stack:
        stack.callback(virtio.close)
        assert len(virtio.read_fds) == 2
        assert virtio.transport_read_fds == (*virtio.read_fds, 99)
        assert virtio.write_fds == ()
        assert virtio.notification_fds == ()

        # Connect a vhost frontend to bluetooth and send SET_BACKEND_REQ_FD (21).
        frontend = stack.enter_context(socket.socket(socket.AF_UNIX))
        frontend.settimeout(1)
        frontend.connect(str(tmp_path / "fds.bt"))
        readable, _, _ = select.select(virtio.read_fds, (), (), 1)
        virtio.service(readable, ())

        calls, guest_calls = socket.socketpair()
        stack.enter_context(calls)
        stack.enter_context(guest_calls)
        frame = _HEADER.pack(21, 9, 0)  # SET_BACKEND_REQ_FD with NEED_REPLY
        socket.send_fds(frontend, [frame], [calls.fileno()])
        readable, _, _ = select.select(virtio.read_fds, (), (), 1)
        virtio.service(readable, ())

        assert len(virtio.notification_fds) == 1
        assert len(virtio.write_fds) == 1

        # Flushing the reply clears write_fds; dropping log.read_fd removes it
        # from transport_read_fds.
        virtio.service((), virtio.write_fds)
        assert frontend.recv(_HEADER.size + len(_ACK)) == _HEADER.pack(21, 5, 8) + _ACK
        assert virtio.write_fds == ()
        log.read_fd = None
        assert virtio.transport_read_fds == virtio.read_fds

    assert virtio.read_fds == ()
    assert virtio.write_fds == ()
    assert virtio.notification_fds == ()
    assert port.connection.closed is True
