# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the BSUML Virtio console sample's short-buffer handling."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


def _load_sample():
    sample_path = (
        Path(__file__).resolve().parents[1] / "samples" / "virtio_console_shell.py"
    )
    spec = importlib.util.spec_from_file_location("virtio_console_shell", sample_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeBuffer:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.written = b""

    def write(self, data: bytes) -> int:
        if len(data) > self.capacity:
            raise ValueError("data does not fit in the guest receive buffer")
        self.written = bytes(data)
        return len(data)


class _FakeBackend:
    def __init__(self, buffers: list[_FakeBuffer]):
        self._buffers = list(buffers)
        self.completed: list[tuple[int, bytes, int]] = []

    def pop(self, queue: int):
        return self._buffers.pop(0) if self._buffers else None

    def complete(self, queue: int, buffer: _FakeBuffer, length: int) -> None:
        self.completed.append((queue, buffer.written, length))


def test_virtio_console_sample_chunks_across_short_buffers(tmp_path) -> None:
    sample = _load_sample()
    console = sample.VirtioConsole(tmp_path / "console.sock")
    backend = _FakeBackend([_FakeBuffer(3), _FakeBuffer(3)])
    console.backend = backend
    console.type("abcd")

    console.deliver_input()

    assert backend.completed == [(0, b"abc", 3), (0, b"d\n", 2)]
    assert not console._input


def test_virtio_console_sample_rejects_zero_capacity_buffer_without_losing_input(
    tmp_path,
) -> None:
    sample = _load_sample()
    console = sample.VirtioConsole(tmp_path / "console.sock")
    console.backend = _FakeBackend([_FakeBuffer(0)])
    console.type("abc")

    with pytest.raises(ValueError, match="empty input buffer"):
        console.deliver_input()

    assert list(console._input) == [b"abc\n"]
