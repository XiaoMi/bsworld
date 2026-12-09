# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller to Host data flow control (Core 6.3, Vol 4, Part E, 4.2).

HCI_Host_Buffer_Size gives the Host's ACL packet length and buffer count
(7.3.39). The Controller fragments received data to that length. While
HCI_Set_Controller_To_Host_Flow_Control has turned flow control on for ACL
(7.3.38), it sends no more packets than the Host has free buffers. The Host
frees buffers with HCI_Host_Number_Of_Completed_Packets (7.3.40), and frees
those of a handle when it receives Disconnection Complete (4.3).

Until it has gone to the Host, a received LL data PDU holds one of its
connection's ``rx_packet_count`` Link Layer receive buffers. With none free, the
Link Layer does not acknowledge new data PDUs and the peer resends them
(Vol 6, Part B, 4.5.9.1). Held PDUs leave in arrival order across all handles.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from bscontroller import hci

FLOW_CONTROL_ACL = 0x01
"""Flow_Control_Enable bit for HCI ACL Data packets (7.3.38)."""
FLOW_CONTROL_MAX = 0x03


@dataclass
class _ReceivedPdu:
    handle: int
    continuation: bool
    data: bytes
    sent: int = 0


class HostDataFlow:
    """HCI ACL Data packets from the Controller to the Host."""

    def __init__(
        self, send: Callable[[hci.HCI_AclDataPacket], None], rx_packet_count: int
    ) -> None:
        self._send = send
        self.rx_packet_count = rx_packet_count
        self.reset()

    def reset(self) -> None:
        """Power-on and Reset state: flow control off, any length, no limit."""
        self.enabled = False
        self.packet_length: int | None = None
        self.packet_count: int | None = None
        self._pending: Counter[int] = Counter()
        self._held: deque[_ReceivedPdu] = deque()

    def set_enabled(self, enabled: bool) -> None:
        """Turn flow control on or off; it starts with every Host buffer free."""
        self.enabled = enabled
        self._pending.clear()
        self._flush()

    def set_buffer_size(self, packet_length: int, packet_count: int) -> None:
        self.packet_length = packet_length
        self.packet_count = packet_count
        self._flush()

    def ready(self, handle: int) -> bool:
        """Whether ``handle`` has a free Link Layer receive buffer."""
        held = sum(1 for pdu in self._held if pdu.handle == handle)
        return held < self.rx_packet_count

    def receive(self, handle: int, continuation: bool, data: bytes) -> None:
        """Take a received LL data PDU into a receive buffer, then send what
        the Host has buffers for."""
        self._held.append(_ReceivedPdu(handle, continuation, data))
        self._flush()

    def pending(self, handle: int) -> int:
        """Packets sent on ``handle`` that the Host has not completed."""
        return self._pending[handle]

    def complete(self, handles: Sequence[int], counts: Sequence[int]) -> bool:
        """Free the Host buffers it completed; False if it completes more
        packets on a handle than were sent, and nothing is freed."""
        completed = Counter[int]()
        for handle, count in zip(handles, counts, strict=True):
            completed[handle] += count
        if any(count > self._pending[handle] for handle, count in completed.items()):
            return False
        self._pending -= completed
        self._flush()
        return True

    def release(self, handle: int) -> None:
        """The Host has flushed ``handle``: free its buffers and drop the data
        still held for it."""
        del self._pending[handle]
        self._held = deque(pdu for pdu in self._held if pdu.handle != handle)
        self._flush()

    def _flush(self) -> None:
        while self._held and self._host_has_buffer():
            pdu = self._held[0]
            length = self.packet_length or len(pdu.data) - pdu.sent
            fragment = pdu.data[pdu.sent : pdu.sent + length]
            self._send(
                hci.HCI_AclDataPacket(
                    connection_handle=pdu.handle,
                    pb_flag=(
                        hci.HCI_ACL_PB_CONTINUATION
                        if pdu.continuation or pdu.sent
                        else hci.HCI_ACL_PB_FIRST_FLUSHABLE
                    ),
                    bc_flag=0,
                    data_total_length=len(fragment),
                    data=fragment,
                )
            )
            if self.enabled:
                self._pending[pdu.handle] += 1
            pdu.sent += len(fragment)
            if pdu.sent == len(pdu.data):
                self._held.popleft()

    def _host_has_buffer(self) -> bool:
        return (
            not self.enabled
            or self.packet_count is None
            or self._pending.total() < self.packet_count
        )
