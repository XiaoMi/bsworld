# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""H4 framing of an HCI byte stream (Core Vol 4, Part A)."""

from types import SimpleNamespace

import pytest

from bscontroller.hci.transport import H4Parser


def test_h4_parser_retains_fragmented_headers_payloads_and_adjacent_packets():
    """The H4 parser reassembles fragmented and adjacent packets, rejects bad types."""
    packets = []
    parser = H4Parser(SimpleNamespace(on_packet=packets.append))
    command = bytes.fromhex('01030c00')
    acl = bytes.fromhex('0201000300616263')
    for byte in command + acl:
        parser.feed_data(bytes([byte]))
    assert packets == [command, acl]
    assert parser.buffer == b''
    with pytest.raises(ValueError, match='invalid H4'):
        parser.feed_data(b'\xff')
