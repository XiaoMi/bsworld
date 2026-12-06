# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Scanning, initiating, periodic synchronization and discovery filters at the LL
service boundary.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from bscontroller.address import OwnAddressType
from bscontroller.errors import ErrorCode
from bscontroller.linklayer.api import (
    AddressSnapshot,
    ScanBackoffSnapshot,
    ScanningSnapshot,
    ScanWindowConfig,
    synchronization_snapshot,
)
from bscontroller.linklayer.connection_service import reported_connection
from bscontroller.linklayer.discovery import (
    Initiating,
    PeriodicSync,
    Scanning,
    ScanWindow,
)
from bscontroller.linklayer.transfer import (
    AdvertisingSource,
    SynchronizationSource,
)
from bscontroller.radio.base import Phy

if TYPE_CHECKING:
    from bscontroller.address import Address
    from bscontroller.linklayer.api import (
        InitiatingConfig,
        PeriodicSyncConfig,
        PeriodicSyncSnapshot,
        SyncTransferConfig,
    )
    from bscontroller.linklayer.link import RadioLink

SUCCESS = ErrorCode.SUCCESS
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
DISALLOWED = ErrorCode.COMMAND_DISALLOWED_ERROR
UNKNOWN_ADV = ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR


class DiscoveryService:
    """Validate Host discovery requests and keep the scan configuration the next
    scan enable uses.
    """

    def __init__(self, link: RadioLink, scan_interval_us: int, scan_window_us: int):
        self.link = link
        self._default_scan = (scan_interval_us, scan_window_us)
        self.reset()

    def reset(self) -> None:
        """Restore the default scan parameters with the public address."""
        address = self.link.public_address
        assert address is not None
        self._scan_parameters = Scanning(address, *self._default_scan)

    def refresh_fallback_address(
        self, address: AddressSnapshot, *, random: bool
    ) -> None:
        """Refresh the configured scan's fallback address for its next start.

        Only a configuration whose own address type falls back to this kind of
        address (public or random) follows it. A running scan has its own address.
        """
        scan = self._scan_parameters
        if OwnAddressType(scan.own_address_type).uses_random_fallback == random:
            scan.address = scan.identity_address = address

    @property
    def scan_parameters(self) -> ScanningSnapshot:
        scan = self.link.scan or self._scan_parameters
        return ScanningSnapshot(
            AddressSnapshot(scan.address),
            scan.interval_us,
            scan.window_us,
            scan.active,
            scan.start_us,
            tuple(
                ScanWindowConfig(
                    window.phy, window.interval_us, window.window_us, window.active
                )
                for window in scan.windows
            ),
            scan.duration_us,
            scan.period_us,
            scan.deadline_us,
            scan.filter_policy,
            ScanBackoffSnapshot(
                scan.backoff.count,
                scan.backoff.upper_limit,
                scan.backoff.successes,
                scan.backoff.failures,
            ),
            scan.own_address_type,
            scan.extended,
        )

    def configure_scanning(
        self,
        address: Address,
        interval_us: int,
        window_us: int,
        active: bool,
        policy: int,
        *,
        own_address_type: int = OwnAddressType.PUBLIC,
        extended: bool = False,
        windows: tuple[ScanWindowConfig, ...] = (),
    ) -> int:
        if self.link.scan is not None:
            return DISALLOWED
        self._scan_parameters = Scanning(
            AddressSnapshot(address),
            interval_us,
            window_us,
            active,
            filter_policy=policy,
            own_address_type=own_address_type,
            identity_address=AddressSnapshot(address),
            extended=extended,
            windows=tuple(
                ScanWindow(item.phy, item.interval_us, item.window_us, item.active)
                for item in windows
            ),
        )
        return SUCCESS

    def enable_scanning(
        self,
        enable: bool,
        *,
        extended: bool | None = None,
        duration_us: int = 0,
        period_us: int = 0,
    ) -> int:
        scanning = self.link.roles.scanning
        if not enable:
            scanning.stop()
            return SUCCESS
        scan = self._scan_parameters
        if extended is not None and scan.extended != extended:
            # The Host may enable scanning with the default parameters.
            scan = replace(scan, extended=extended)
        if scanning.active is not None and not scan.extended:
            # A repeated legacy enable only updates Filter_Duplicates (7.8.11).
            return SUCCESS
        fallback = scan.identity_address or scan.address
        # 7.8.11/65: own 0x01/0x03 need the random address regardless of
        # the resolving list.
        if not self.link.privacy.address_available(scan.own_address_type, fallback):
            return INVALID
        address = self.link.privacy.local_address(scan.own_address_type, fallback)
        scanning.start(scan, address, duration_us, period_us)
        return SUCCESS

    def initiating_status(self, peer: Address, use_list: bool) -> int:
        if not use_list and any(
            connection.peer == peer for connection in self.link.connections.values()
        ):
            return ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR
        if self.link.initiating is not None:
            return DISALLOWED
        if not self.link.roles.connections.has_capacity():
            return ErrorCode.CONNECTION_LIMIT_EXCEEDED_ERROR
        return SUCCESS

    def start_initiating(self, config: InitiatingConfig) -> int:
        status = self.initiating_status(config.peer, bool(config.filter_policy))
        if status == SUCCESS:
            address = config.address
            # 7.8.12/66: only policy 0x00 has a peer whose resolving-list entry
            # can replace an unset random fallback.
            if not self.link.privacy.address_available(
                config.own_address_type,
                address,
                config.peer if not config.filter_policy else None,
            ):
                return INVALID
            windows = tuple(
                ScanWindow(item.phy, item.interval_us, item.window_us, item.active)
                for item in config.windows
            )
            parameters = dict(config.phy_parameters)
            first = windows[0] if windows else ScanWindow(Phy.LE_1M, 0, 0)
            item = Initiating(
                address,
                config.peer,
                first.interval_us,
                first.window_us,
                next(iter(parameters.values())),
                self.link.now_us,
                windows=windows,
                phy_parameters=parameters,
                filter_policy=config.filter_policy,
                own_address_type=config.own_address_type,
                identity_address=config.address,
                pawr_advertising=(
                    self.link.advertisers[config.pawr_advertising_handle]
                    if config.pawr_advertising_handle is not None
                    else None
                ),
                pawr_subevent=config.pawr_subevent,
            )
            self.link.roles.scanning.start_initiating(item)
        return status

    def pawr_initiating_status(self, handle: int, subevent: int, phys: int) -> int:
        """Whether Extended Create Connection [v2] can use this train (Vol 4,
        Part E, 7.8.66): an enabled PAwR set with that subevent, on one of the
        initiating PHYs.
        """
        item = self.link.advertisers.get(handle)
        if item is None:
            return UNKNOWN_ADV
        if item.pawr is None or not item.periodic_enabled:
            return DISALLOWED
        if subevent >= item.pawr.num_subevents or not phys & (
            1 << (item.secondary_phy - 1)
        ):
            return INVALID
        return SUCCESS

    def cancel_initiating(self) -> Address | None:
        """Cancel the Host's initiation and return its peer address.

        None if there is no initiation, and also while a sent AUX_CONNECT_REQ
        awaits its response: that request commits the initiation, since the
        answering advertiser becomes the Peripheral. The initiation then stays.
        """
        initiating = self.link.initiating
        if initiating is None or initiating.committed:
            return None
        item = self.link.roles.scanning.cancel_initiating()
        return AddressSnapshot(item.peer) if item is not None else None

    def synchronization_status(self, address: Address, sid: int, use_list: bool) -> int:
        if self.link.sync is not None:
            return DISALLOWED
        synchronization = self.link.roles.synchronization
        trains = (*self.link.syncs.values(), *synchronization.transfers.values())
        if not use_list and any(
            train.address == address and train.sid == sid for train in trains
        ):
            return ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR
        if len(trains) >= self.link.config.max_periodic_syncs:
            return ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR
        return SUCCESS

    def start_synchronizing(self, config: PeriodicSyncConfig) -> int:
        status = self.synchronization_status(
            config.address, config.sid, config.use_list
        )
        if status != SUCCESS:
            return status
        sync = PeriodicSync(
            config.address,
            config.sid,
            config.timeout_us,
            skip=config.skip,
            reports_enabled=config.reports_enabled,
            use_list=config.use_list,
            filter_duplicates=config.filter_duplicates,
        )
        self.link.roles.synchronization.start(sync)
        return SUCCESS

    def cancel_synchronizing(self) -> PeriodicSyncSnapshot | None:
        sync = self.link.sync
        if sync is None or sync.established:
            return None
        self.link.roles.synchronization.cancel()
        return synchronization_snapshot(sync)

    def terminate_synchronization(self, handle: int) -> int:
        if handle not in self.link.syncs:
            return UNKNOWN_ADV
        self.link.roles.synchronization.terminate(handle)
        return SUCCESS

    def configure_periodic_reports(
        self, handle: int, *, enabled: bool, filter_duplicates: bool
    ) -> int:
        if handle not in self.link.syncs:
            return UNKNOWN_ADV
        self.link.roles.synchronization.configure_reports(
            handle, enabled=enabled, filter_duplicates=filter_duplicates
        )
        return SUCCESS

    def sync_subevents_status(self, handle: int, subevents: tuple[int, ...]) -> int:
        """Whether a synchronized train can listen to these subevents only."""
        sync = self.link.syncs.get(handle)
        if sync is None:
            return UNKNOWN_ADV
        if sync.pawr is None:
            return DISALLOWED
        if len(subevents) > sync.pawr.timing.num_subevents or any(
            subevent >= sync.pawr.timing.num_subevents for subevent in subevents
        ):
            return INVALID
        return SUCCESS

    def set_sync_subevents(
        self, handle: int, subevents: tuple[int, ...], *, include_tx_power: bool
    ) -> int:
        """Synchronize with these PAwR subevents only (Vol 4, Part E, 7.8.127)."""
        status = self.sync_subevents_status(handle, subevents)
        if status == SUCCESS:
            self.link.roles.synchronization.set_subevents(
                self.link.syncs[handle], subevents, include_tx_power
            )
        return status

    def set_response_data(
        self,
        handle: int,
        request_event: int,
        request_subevent: int,
        response_subevent: int,
        slot: int,
        data: bytes,
    ) -> int:
        """Send Host data in one response slot (Vol 4, Part E, 7.8.126)."""
        sync = self.link.syncs.get(handle)
        if sync is None:
            return UNKNOWN_ADV
        return self.link.roles.synchronization.respond(
            sync, request_event, request_subevent, response_subevent, slot, data
        )

    def transfer_synchronization(
        self, handle: int, service_data: int, sync_handle: int
    ) -> int:
        """Send a synchronized train's SyncInfo (Vol 4, Part E, 7.8.89)."""
        sync = self.link.syncs.get(sync_handle)
        if sync is None:
            return UNKNOWN_ADV
        connection = reported_connection(self.link, handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        return connection.llcp.transfer(
            SynchronizationSource(self.link.syncs, sync), service_data
        )

    def transfer_advertising(
        self, handle: int, service_data: int, advertising_handle: int
    ) -> int:
        """Send a local set's current periodic SyncInfo (Vol 4, Part E, 7.8.90)."""
        item = self.link.advertisers.get(advertising_handle)
        if item is None or not item.extended:
            return UNKNOWN_ADV
        if not item.periodic_enabled:
            return DISALLOWED
        connection = reported_connection(self.link, handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        return connection.llcp.transfer(
            AdvertisingSource(item, item.periodic_aa), service_data
        )

    def configure_sync_transfer(self, handle: int, config: SyncTransferConfig) -> int:
        """Set a connection's transfer mode; already received information keeps
        the mode it was received with (Vol 4, Part E, 7.8.91).
        """
        connection = reported_connection(self.link, handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        connection.sync_transfer = config
        return SUCCESS

    def configure_default_sync_transfer(self, config: SyncTransferConfig) -> None:
        """Set the transfer mode of later connections only (Vol 4, Part E, 7.8.92)."""
        self.link.sync_transfer = config

    @property
    def active_scan_extended(self) -> bool | None:
        scan = self.link.scan
        return scan.extended if scan is not None else None

    @property
    def scanning_enabled(self) -> bool:
        return self.link.scan is not None

    @property
    def synchronizing(self) -> bool:
        return self.link.sync is not None

    def filter_in_use(self) -> bool:
        return (
            any(
                item.enabled and item.filter_policy
                for item in self.link.advertisers.values()
            )
            or bool(self.link.scan and self.link.scan.filter_policy)
            or bool(self.link.initiating and self.link.initiating.filter_policy)
        )

    def add_monitored_advertiser(
        self, address: Address, low: int, high: int, timeout: int
    ) -> int:
        return self.link.monitoring.add(AddressSnapshot(address), low, high, timeout)

    def remove_monitored_advertiser(self, address: Address) -> int:
        return self.link.monitoring.remove(AddressSnapshot(address))

    def clear_monitored_advertisers(self) -> None:
        self.link.monitoring.clear()

    def enable_advertiser_monitoring(self, enabled: bool) -> None:
        self.link.monitoring.enable(enabled)

    def edit_filter(self, address: Address | None, add: bool, capacity: int) -> int:
        if self.filter_in_use():
            return DISALLOWED
        items = self.link.accept_list
        if address is None:
            items.clear()
        elif add:
            if address not in items and len(items) >= capacity:
                return ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR
            items.add(AddressSnapshot(address))
        else:
            items.discard(address)
        return SUCCESS

    def edit_periodic_list(
        self, key: tuple[Address, int] | None, add: bool, capacity: int
    ) -> int:
        if self.link.sync is not None:
            return DISALLOWED
        items = self.link.periodic_advertiser_list
        if key is None:
            items.clear()
        elif add:
            if key in items:
                return INVALID
            if len(items) >= capacity:
                return ErrorCode.MEMORY_CAPACITY_EXCEEDED_ERROR
            items.add((AddressSnapshot(key[0]), key[1]))
        else:
            if key not in items:
                return UNKNOWN_ADV
            items.remove(key)
        return SUCCESS
