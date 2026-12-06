# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unix socket behavior of the external Host sample."""

import asyncio

import pytest

from bscontroller import HostPort
from samples.serve import H4Server, listening

RESET = bytes.fromhex('01030c00')
COMPLETE = bytes.fromhex('040e0401030c00')


@pytest.mark.asyncio
async def test_half_close_drains_controller_output(tmp_path, caplog):
    """A Host can finish sending commands while it still reads every reply."""
    socket_path = tmp_path / 'hci.sock'
    loop = asyncio.get_running_loop()

    class Controller:
        def set_packet_sink(self, sink):
            self.sink = sink

        def on_packet(self, packet):
            assert packet == RESET
            loop.call_soon(self.sink.on_packet, COMPLETE)

    count = 1_000
    controller = Controller()
    link = HostPort(controller)
    with listening(socket_path) as listener:
        async with H4Server(link, listener) as server, asyncio.timeout(5):
            reader, writer = await asyncio.open_unix_connection(socket_path)
            try:
                writer.write(RESET * count)
                writer.write_eof()
                assert await reader.read() == COMPLETE * count
                await server.finished
            finally:
                writer.close()
                await writer.wait_closed()
    assert controller.sink is None
    assert 'Unhandled exception in client_connected_cb' not in caplog.text
    assert not socket_path.exists()
