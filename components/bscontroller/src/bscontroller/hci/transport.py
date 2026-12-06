# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""H4 framing between a Host and a Controller."""

from __future__ import annotations

from typing import Protocol


class TransportSink(Protocol):
    def on_packet(self, packet: bytes) -> None: ...


class H4Parser:
    """Deliver complete H4 packets to the sink as byte chunks arrive.

    Call ``feed_data(data)`` for each received chunk. The parser keeps a
    partial frame in ``buffer`` and calls ``sink.on_packet(packet)`` once per
    complete packet, including its H4 type byte. An unknown H4 packet type
    raises ``ValueError``.
    """

    def __init__(self, sink: TransportSink):
        self.sink = sink
        self.buffer = bytearray()

    def feed_data(self, data: bytes) -> None:
        self.buffer.extend(data)
        while self.buffer:
            packet_type = self.buffer[0]
            header_size = {1: 4, 2: 5, 3: 4, 4: 3, 5: 5}.get(packet_type)
            if header_size is None:
                raise ValueError(f'invalid H4 packet type: {packet_type}')
            if len(self.buffer) < header_size:
                return
            if packet_type in (2, 5):
                length = int.from_bytes(self.buffer[3:5], 'little')
                if packet_type == 5:
                    length &= 0x3FFF
            else:
                length = self.buffer[header_size - 1]
            total = header_size + length
            if len(self.buffer) < total:
                return
            packet = bytes(self.buffer[:total])
            del self.buffer[:total]
            self.sink.on_packet(packet)
