# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""CIS, BIG, and ISO data event reporting and credit/assembly state."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bscontroller import hci
from bscontroller.hci.buffers import DataBuffers
from bscontroller.linklayer.api import BigSnapshot, CisEstablished
from bscontroller.linklayer.isoal import IsoSdu

if TYPE_CHECKING:
    from bscontroller.hci.controller import Controller
    from bscontroller.hci.event_emitter import EventEmitter
    from bscontroller.linklayer.bis import BigInfo
    from bscontroller.linklayer.service import LinkLayerService

logger = logging.getLogger(__name__)
SUCCESS = hci.HCI_ErrorCode.SUCCESS


@dataclass
class IsoAssembly:
    sequence_number: int
    length: int
    reference_us: int
    data: bytearray = field(default_factory=bytearray)


class IsoEventReporter:
    """Own ISO buffer, SDU assembly, and CIS credit-deferral state."""

    def __init__(
        self,
        controller: Controller,
        emitter: EventEmitter,
        ll_provider: Callable[[], LinkLayerService],
    ):
        self.controller = controller
        self._emitter = emitter
        self._ll = ll_provider
        config = controller.config
        self.iso_buffers = DataBuffers(
            f'{controller.name} ISO', config.iso_packet_length, config.iso_packet_count
        )
        # CIS handles known to the Host and whether CIS Established was sent for each.
        self.iso_assemblies: dict[int, IsoAssembly] = {}
        self.cis_established: dict[int, bool] = {}
        self.deferred_cis_credits: dict[int, int] = {}

    def reset(self) -> None:
        self.iso_buffers.reset()
        self.iso_assemblies.clear()
        self.cis_established.clear()
        self.deferred_cis_credits.clear()

    def track_cis(self, handle: int) -> None:
        self.cis_established[handle] = False

    def release_cis(self, handle: int) -> None:
        self.cis_established.pop(handle, None)
        self.deferred_cis_credits.pop(handle, None)
        self.iso_buffers.release(handle)

    def prune_removed_cigs(self) -> None:
        ll = self._ll()
        for handle in tuple(self.cis_established):
            if not ll.cig.contains(handle):
                self.release_cis(handle)

    def on_cis_request(
        self, acl_handle: int, cis_handle: int, cig_id: int, cis_id: int
    ) -> bool:
        """LE CIS Request (Vol 4, Part E, 7.7.65.26)."""
        if not self._emitter.emit(
            hci.HCI_LE_CIS_Request_Event(acl_handle, cis_handle, cig_id, cis_id)
        ):
            return False
        self.track_cis(cis_handle)
        return True

    def on_cis_established(self, result: CisEstablished, status: int) -> None:
        """LE CIS Established (Vol 4, Part E, 7.7.65.25)."""
        parameters = dict(
            status=status,
            connection_handle=result.connection_handle,
            cig_sync_delay=result.cig_sync_delay,
            cis_sync_delay=result.cis_sync_delay,
            transport_latency_c_to_p=result.transport_latency_c_to_p,
            transport_latency_p_to_c=result.transport_latency_p_to_c,
            phy_c_to_p=result.phy_c_to_p,
            phy_p_to_c=result.phy_p_to_c,
            nse=result.nse,
            bn_c_to_p=result.bn_c_to_p,
            bn_p_to_c=result.bn_p_to_c,
            ft_c_to_p=result.ft_c_to_p,
            ft_p_to_c=result.ft_p_to_c,
            max_pdu_c_to_p=result.max_pdu_c_to_p,
            max_pdu_p_to_c=result.max_pdu_p_to_c,
            iso_interval=result.iso_interval,
        )
        event_type = self._emitter.le_event_version(
            hci.HCI_LE_CIS_Established_V2_Event, hci.HCI_LE_CIS_Established_Event
        )
        if event_type is hci.HCI_LE_CIS_Established_V2_Event:
            parameters.update(
                sub_interval=result.sub_interval,
                max_sdu_c_to_p=result.max_sdu_c_to_p,
                max_sdu_p_to_c=result.max_sdu_p_to_c,
                sdu_interval_c_to_p=result.sdu_interval_c_to_p,
                sdu_interval_p_to_c=result.sdu_interval_p_to_c,
                framing=result.framing,
            )
        sent = event_type is not None and self._emitter.emit(event_type(**parameters))
        handle = result.connection_handle
        if status != SUCCESS:
            if not self._ll().cig.contains(handle):
                self.release_cis(handle)
        elif sent and not self.cis_established.get(handle):
            self.cis_established[handle] = True
            if count := self.deferred_cis_credits.pop(handle, 0):
                self._report_completed_packets(handle, count)

    def on_cis_disconnected(self, cis_handle: int, reason: int) -> None:
        """Report CIS termination without removing its ACL record."""
        sent = self._emitter.emit(
            hci.HCI_Disconnection_Complete_Event(SUCCESS, cis_handle, reason)
        )
        if sent or not self._ll().cig.contains(cis_handle):
            self.release_cis(cis_handle)

    @staticmethod
    def _big_event_parameters(group: BigSnapshot, status: int):
        """Fields shared by Create BIG Complete and BIG Sync Established."""
        info = group.info
        return dict(
            status=status,
            big_handle=group.handle,
            transport_latency_big=info.transport_latency_us if info else 0,
            nse=info.nse if info else 0,
            bn=info.bn if info else 0,
            pto=info.pto if info else 0,
            irc=info.irc if info else 0,
            max_pdu=info.max_pdu if info else 0,
            iso_interval=info.iso_interval if info else 0,
            connection_handle=group.stream_handles if status == SUCCESS else (),
        )

    def on_big_created(self, group: BigSnapshot, status: int) -> None:
        """LE Create BIG Complete (Vol 4, Part E, 7.7.65.27)."""
        info = group.info
        self._emitter.emit(
            hci.HCI_LE_Create_BIG_Complete_Event(
                **self._big_event_parameters(group, status),
                big_sync_delay=info.sync_delay_us if info else 0,
                phy=int(info.phy) if info else 0,
            )
        )

    def on_big_terminated(self, handle: int, reason: int) -> None:
        """LE Terminate BIG Complete (Vol 4, Part E, 7.7.65.28)."""
        self._emitter.emit(hci.HCI_LE_Terminate_BIG_Complete_Event(handle, reason))

    def on_big_synchronized(self, group: BigSnapshot, status: int) -> None:
        """LE BIG Sync Established (Vol 4, Part E, 7.7.65.29)."""
        self._emitter.emit(
            hci.HCI_LE_BIG_Sync_Established_Event(
                **self._big_event_parameters(group, status)
            )
        )

    def on_big_lost(self, handle: int, reason: int) -> None:
        """LE BIG Sync Lost (Vol 4, Part E, 7.7.65.30)."""
        self._emitter.emit(hci.HCI_LE_BIG_Sync_Lost_Event(handle, reason))

    def on_big_info(self, sync_handle: int, info: BigInfo) -> None:
        """LE BIGInfo Advertising Report (Vol 4, Part E, 7.7.65.34)."""
        self._emitter.emit(
            hci.HCI_LE_BIGInfo_Advertising_Report_Event(
                sync_handle,
                info.num_bis,
                info.nse,
                info.iso_interval,
                info.bn,
                info.pto,
                info.irc,
                info.max_pdu,
                info.sdu_interval_us,
                info.max_sdu,
                int(info.phy),
                1 + info.framing_mode if info.framed else 0,
                int(info.encrypted),
            )
        )

    def on_iso_received(self, handle: int, sdu: IsoSdu) -> None:
        """Deliver one SDU as ordered HCI ISO fragments (Vol 4, Part E, 5.4.5)."""
        size = self.controller.config.iso_packet_length
        timestamped = size >= 9
        overhead = 8 if timestamped else 4
        offset = 0
        while True:
            first = offset == 0
            capacity = size - overhead if first else size
            fragment = sdu.data[offset : offset + capacity]
            offset += len(fragment)
            last = offset == len(sdu.data)
            self.controller.send_hci_packet(
                hci.HCI_IsoDataPacket(
                    connection_handle=handle,
                    data_total_length=len(fragment) + (overhead if first else 0),
                    iso_sdu_fragment=fragment,
                    pb_flag=2 if first and last else 0 if first else 3 if last else 1,
                    time_stamp=sdu.reference_us & 0xFFFFFFFF
                    if first and timestamped
                    else None,
                    packet_sequence_number=sdu.sequence_number if first else None,
                    iso_sdu_length=len(sdu.data) if first else None,
                    packet_status_flag=int(sdu.status) if first else None,
                )
            )
            if last:
                break

    def on_iso_packet(self, packet: hci.HCI_IsoDataPacket) -> None:
        ll = self._ll()
        handle = packet.connection_handle
        active = ll.iso.accepts_data(handle)
        if not active and handle not in self.cis_established:
            if not ll.cig.contains(handle):
                logger.warning('No active ISO data handle 0x%04X', handle)
            return
        if not self.iso_buffers.acquire(handle, packet.data_total_length):
            return
        limits = ll.iso.tx_limits(handle) if active else None
        if (
            limits is not None
            and (sdu := self._assemble_iso(packet, ll.now_us, *limits)) is not None
        ):
            ll.iso.enqueue_sdu(handle, sdu)
        else:
            # Copied fragments return credit immediately so a one-buffer Host
            # can send the rest. A queued SDU retains the last fragment's credit.
            self.on_iso_completed(handle, 1)

    def _assemble_iso(
        self,
        packet: hci.HCI_IsoDataPacket,
        now_us: int,
        max_sdu: int,
        controller_delay_us: int,
    ) -> IsoSdu | None:
        handle = packet.connection_handle
        assemblies = self.iso_assemblies
        if packet.pb_flag in (0, 2):  # First fragment or complete SDU (4.E.5.4.5).
            assemblies.pop(handle, None)
            length, sequence = packet.iso_sdu_length, packet.packet_sequence_number
            if sequence is None or length is None or not 0 <= length <= max_sdu:
                return None
            timestamp = packet.time_stamp
            reference_us = (
                now_us - controller_delay_us
                if timestamp is None
                else now_us
                + ((timestamp - now_us + (1 << 31)) & 0xFFFFFFFF)
                - (1 << 31)
            )
            assemblies[handle] = IsoAssembly(sequence, length, reference_us)
        assembly = assemblies.get(handle)
        if assembly is None:
            return None
        assembly.data.extend(packet.iso_sdu_fragment)
        last = packet.pb_flag in (2, 3)
        size = len(assembly.data)
        if last or size > assembly.length:
            del assemblies[handle]
        if last and size == assembly.length:
            return IsoSdu(
                assembly.sequence_number, bytes(assembly.data), assembly.reference_us
            )
        return None

    def on_iso_tx_reset(self, handle: int) -> None:
        self.iso_assemblies.pop(handle, None)

    def on_iso_completed(self, handle: int, count: int) -> None:
        self.iso_buffers.complete(handle, count)
        # Vol 4, Part E, 7.7.19: report this handle only after CIS Established.
        if self.cis_established.get(handle) is False:
            # Flushed packets release storage now. A conforming Host could
            # have used at most the advertised pool before receiving credit.
            self.deferred_cis_credits[handle] = min(
                self.deferred_cis_credits.get(handle, 0) + count,
                self.iso_buffers.packet_count,
            )
            return
        self._report_completed_packets(handle, count)

    def _report_completed_packets(self, handle: int, count: int) -> None:
        self._emitter.emit(hci.HCI_Number_Of_Completed_Packets_Event([handle], [count]))
