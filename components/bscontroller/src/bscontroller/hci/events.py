# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Translate Link Layer notifications into Controller-owned HCI events."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from bscontroller import hci
from bscontroller.linklayer.api import (
    AdvertisingTermination,
    BigSnapshot,
    CisEstablished,
    ConnectionSnapshot,
    PeriodicSyncSnapshot,
)
from bscontroller.radio.base import Phy

if TYPE_CHECKING:
    from bscontroller.hci.acl_events import AclEventReporter
    from bscontroller.hci.context import LeControllerContext
    from bscontroller.hci.controller import Controller
    from bscontroller.hci.event_emitter import EventEmitter
    from bscontroller.hci.iso_events import IsoEventReporter
    from bscontroller.hci.scan_events import ScanEventReporter
    from bscontroller.linklayer.bis import BigInfo
    from bscontroller.linklayer.isoal import IsoSdu
    from bscontroller.linklayer.service import LinkLayerService

AdvertisingReport = hci.HCI_LE_Extended_Advertising_Report_Event


class LeControllerEvents:
    """Notification sink routing LL events to scan, ACL, and ISO reporters."""

    def __init__(self, context: LeControllerContext):
        self._context = context

    @property
    def controller(self) -> Controller:
        return self._context.controller

    @property
    def ll(self) -> LinkLayerService:
        return self._context.ll

    @property
    def event_emitter(self) -> EventEmitter:
        return self._context.event_emitter

    @property
    def scan_events(self) -> ScanEventReporter:
        return self._context.scan_events

    @property
    def acl_events(self) -> AclEventReporter:
        return self._context.acl_events

    @property
    def iso_events(self) -> IsoEventReporter:
        return self._context.iso_events

    def trace(self, message: str | Callable[[], str]) -> None:
        self.controller.trace(message)

    def _emit_hci_packet(self, packet: hci.HCI_Event | None) -> bool:
        return self.event_emitter.emit(packet)

    @property
    def local_version(self) -> tuple[int, int, int]:
        return (
            self.controller.config.lmp_version,
            self.controller.config.manufacturer,
            self.controller.config.lmp_subversion,
        )

    # -- Scan, advertising, periodic sync, and PAwR events ------------------

    def on_scan_timeout(self):
        self.scan_events.on_scan_timeout()

    def on_scan_period(self):
        self.scan_events.on_scan_period()

    def on_advertisement(
        self,
        address,
        data,
        rssi,
        report,
        sid,
        interval,
        tx_power,
        *,
        target=None,
        primary_phy=Phy.LE_1M,
        secondary_phy=Phy.LE_1M,
    ):
        self.scan_events.on_advertisement(
            address,
            data,
            rssi,
            report,
            sid,
            interval,
            tx_power,
            target=target,
            primary_phy=primary_phy,
            secondary_phy=secondary_phy,
        )

    def on_advertising_ended(self, item: AdvertisingTermination, status):
        self.scan_events.on_advertising_ended(item, status)

    def on_monitored_advertiser(self, address, condition):
        self.scan_events.on_monitored_advertiser(address, condition)

    def on_scan_request(self, handle: int, peer):
        self.scan_events.on_scan_request(handle, peer)

    def on_sync_established(self, sync: PeriodicSyncSnapshot, status):
        self.scan_events.on_sync_established(sync, status)

    def on_sync_transfer_received(self, sync: PeriodicSyncSnapshot, status):
        self.scan_events.on_sync_transfer_received(sync, status)

    def on_periodic_report(
        self,
        sync: PeriodicSyncSnapshot,
        data,
        rssi,
        tx_power,
        data_status=AdvertisingReport.DATA_COMPLETE,
        *,
        counter=0,
        subevent=None,
    ):
        self.scan_events.on_periodic_report(
            sync,
            data,
            rssi,
            tx_power,
            data_status,
            counter=counter,
            subevent=subevent,
        )

    def on_subevent_data_request(self, handle: int, start, count):
        self.scan_events.on_subevent_data_request(handle, start, count)

    def on_response_report(self, handle: int, subevent, transmitted, responses):
        self.scan_events.on_response_report(handle, subevent, transmitted, responses)

    def on_sync_lost(self, sync: PeriodicSyncSnapshot):
        self.scan_events.on_sync_lost(sync)

    # -- ACL connection, security, LLCP, and flow events --------------------

    def on_long_term_key_request(self, connection: ConnectionSnapshot, rand, ediv):
        self.acl_events.on_long_term_key_request(connection, rand, ediv)

    def on_encryption_changed(self, connection: ConnectionSnapshot, status, refresh):
        self.acl_events.on_encryption_changed(connection, status, refresh)

    def on_authenticated_payload_timeout(self, connection: ConnectionSnapshot):
        self.acl_events.on_authenticated_payload_timeout(connection)

    def on_remote_features(self, connection: ConnectionSnapshot, status):
        self.acl_events.on_remote_features(connection, status)

    def on_peer_sca(self, connection: ConnectionSnapshot, status: int, sca: int):
        self.acl_events.on_peer_sca(connection, status, sca)

    def on_remote_features_all(
        self,
        connection: ConnectionSnapshot,
        status: int,
        maximum: int,
        valid: int,
        features: bytes,
    ) -> None:
        self.acl_events.on_remote_features_all(
            connection, status, maximum, valid, features
        )

    def on_remote_version(self, connection: ConnectionSnapshot, status):
        self.acl_events.on_remote_version(connection, status)

    def on_connection_updated(self, connection: ConnectionSnapshot, status):
        self.acl_events.on_connection_updated(connection, status)

    def on_subrate_change(
        self,
        connection: ConnectionSnapshot,
        status: int,
        factor: int,
        latency: int,
        continuation: int,
        timeout: int,
    ) -> None:
        self.acl_events.on_subrate_change(
            connection, status, factor, latency, continuation, timeout
        )

    def on_connection_rate_changed(
        self,
        connection: ConnectionSnapshot,
        status: int,
        interval: int,
        factor: int,
        latency: int,
        continuation: int,
        timeout: int,
    ) -> None:
        self.acl_events.on_connection_rate_changed(
            connection, status, interval, factor, latency, continuation, timeout
        )

    def on_frame_space_updated(
        self,
        connection: ConnectionSnapshot,
        status: int,
        initiator: int,
        space: int,
        phys: int,
        spacing: int,
    ) -> None:
        self.acl_events.on_frame_space_updated(
            connection, status, initiator, space, phys, spacing
        )

    def on_remote_parameters(
        self, connection: ConnectionSnapshot, minimum, maximum, latency, timeout
    ):
        self.acl_events.on_remote_parameters(
            connection, minimum, maximum, latency, timeout
        )

    def on_phy_updated(self, connection: ConnectionSnapshot, status):
        self.acl_events.on_phy_updated(connection, status)

    def on_data_length_changed(self, connection: ConnectionSnapshot):
        self.acl_events.on_data_length_changed(connection)

    def on_transmit_power_reporting(
        self, connection: ConnectionSnapshot, status, reason, phy, power, flags, delta
    ):
        self.acl_events.on_transmit_power_reporting(
            connection, status, reason, phy, power, flags, delta
        )

    def on_path_loss_threshold(self, connection: ConnectionSnapshot, path_loss, zone):
        self.acl_events.on_path_loss_threshold(connection, path_loss, zone)

    def on_connected(self, connection: ConnectionSnapshot):
        self.acl_events.on_connected(connection)

    def on_disconnected(self, connection: ConnectionSnapshot, reason):
        self.acl_events.on_disconnected(connection, reason)

    def acl_receive_ready(self, handle: int) -> bool:
        return self.acl_events.acl_receive_ready(handle)

    def on_acl_received(self, handle: int, continuation, data):
        self.acl_events.on_acl_received(handle, continuation, data)

    def on_connect_failed(self, peer, status):
        self.acl_events.on_connect_failed(peer, status)

    def on_acl_completed(self, handle: int, count: int):
        self.acl_events.on_acl_completed(handle, count)

    # -- CIS, BIG, and ISO data events --------------------------------------

    def on_cis_request(
        self, acl_handle: int, cis_handle: int, cig_id: int, cis_id: int
    ) -> bool:
        return self.iso_events.on_cis_request(acl_handle, cis_handle, cig_id, cis_id)

    def on_cis_established(self, result: CisEstablished, status: int):
        self.iso_events.on_cis_established(result, status)

    def on_cis_disconnected(self, cis_handle: int, reason: int):
        self.iso_events.on_cis_disconnected(cis_handle, reason)

    def on_big_created(self, group: BigSnapshot, status: int):
        self.iso_events.on_big_created(group, status)

    def on_big_terminated(self, handle: int, reason: int):
        self.iso_events.on_big_terminated(handle, reason)

    def on_big_synchronized(self, group: BigSnapshot, status: int):
        self.iso_events.on_big_synchronized(group, status)

    def on_big_lost(self, handle: int, reason: int):
        self.iso_events.on_big_lost(handle, reason)

    def on_big_info(self, sync_handle: int, info: BigInfo):
        self.iso_events.on_big_info(sync_handle, info)

    def on_iso_received(self, handle: int, sdu: IsoSdu):
        self.iso_events.on_iso_received(handle, sdu)

    def on_iso_tx_reset(self, handle: int) -> None:
        self.iso_events.on_iso_tx_reset(handle)

    def on_iso_completed(self, handle: int, count: int):
        self.iso_events.on_iso_completed(handle, count)
