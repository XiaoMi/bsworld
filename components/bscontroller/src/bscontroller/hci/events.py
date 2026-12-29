# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Translate Link Layer notifications into Controller-owned HCI events."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bscontroller.hci.context import LeControllerContext
    from bscontroller.linklayer.service import LinkLayerService


class LeControllerEvents:
    """Bind the Link Layer notification sink to the three HCI reporters."""

    def __init__(self, context: LeControllerContext):
        self._context = context
        self.controller = context.controller
        self.trace = context.controller.trace

        scan = context.scan_events
        self.on_scan_timeout = scan.on_scan_timeout
        self.on_scan_period = scan.on_scan_period
        self.on_advertisement = scan.on_advertisement
        self.on_advertising_ended = scan.on_advertising_ended
        self.on_monitored_advertiser = scan.on_monitored_advertiser
        self.on_scan_request = scan.on_scan_request
        self.on_sync_established = scan.on_sync_established
        self.on_sync_transfer_received = scan.on_sync_transfer_received
        self.on_periodic_report = scan.on_periodic_report
        self.on_subevent_data_request = scan.on_subevent_data_request
        self.on_response_report = scan.on_response_report
        self.on_sync_lost = scan.on_sync_lost

        acl = context.acl_events
        self.on_long_term_key_request = acl.on_long_term_key_request
        self.on_encryption_changed = acl.on_encryption_changed
        self.on_authenticated_payload_timeout = acl.on_authenticated_payload_timeout
        self.on_remote_features = acl.on_remote_features
        self.on_peer_sca = acl.on_peer_sca
        self.on_remote_features_all = acl.on_remote_features_all
        self.on_remote_version = acl.on_remote_version
        self.on_connection_updated = acl.on_connection_updated
        self.on_subrate_change = acl.on_subrate_change
        self.on_connection_rate_changed = acl.on_connection_rate_changed
        self.on_frame_space_updated = acl.on_frame_space_updated
        self.on_remote_parameters = acl.on_remote_parameters
        self.on_phy_updated = acl.on_phy_updated
        self.on_data_length_changed = acl.on_data_length_changed
        self.on_transmit_power_reporting = acl.on_transmit_power_reporting
        self.on_path_loss_threshold = acl.on_path_loss_threshold
        self.on_connected = acl.on_connected
        self.on_disconnected = acl.on_disconnected
        self.acl_receive_ready = acl.acl_receive_ready
        self.on_acl_received = acl.on_acl_received
        self.on_connect_failed = acl.on_connect_failed
        self.on_acl_completed = acl.on_acl_completed

        iso = context.iso_events
        self.on_cis_request = iso.on_cis_request
        self.on_cis_established = iso.on_cis_established
        self.on_cis_disconnected = iso.on_cis_disconnected
        self.on_big_created = iso.on_big_created
        self.on_big_terminated = iso.on_big_terminated
        self.on_big_synchronized = iso.on_big_synchronized
        self.on_big_lost = iso.on_big_lost
        self.on_big_info = iso.on_big_info
        self.on_iso_received = iso.on_iso_received
        self.on_iso_tx_reset = iso.on_iso_tx_reset
        self.on_iso_completed = iso.on_iso_completed

    @property
    def ll(self) -> LinkLayerService:
        return self._context.ll

    @property
    def local_version(self) -> tuple[int, int, int]:
        config = self.controller.config
        return config.lmp_version, config.manufacturer, config.lmp_subversion
