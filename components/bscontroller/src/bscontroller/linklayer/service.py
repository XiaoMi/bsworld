# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Controller-side LL service boundary, independent of HCI packets and transport.

HCI supplies decoded configuration and converts returned Controller error codes
into responses. This boundary validates configuration and delegates lifetime
changes to LL role owners; RadioLink drives their prepared activities. Queries
return detached values. See Core Vol 1, Part A, 2.1.2.1-2.1.2.3.

Advertising, discovery, connection and ISO operations live in domain
sub-services; this class keeps the Controller-wide settings.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bscontroller.capabilities import (
    CONTROLLER_SUPPORTED_PHY_MASK,
)
from bscontroller.errors import ErrorCode
from bscontroller.linklayer import (
    LEGACY_ADVERTISING_HANDLE,
    LL_SCA_500_PPM,
    LL_SCA_MAX,
)
from bscontroller.linklayer.advertising_service import AdvertisingService
from bscontroller.linklayer.api import AddressSnapshot
from bscontroller.linklayer.connection_rate import (
    MIN_RATE_INTERVAL,
    ConnectionRateParameters,
)
from bscontroller.linklayer.connection_service import ConnectionService
from bscontroller.linklayer.discovery_service import DiscoveryService
from bscontroller.linklayer.features import LeFeature, LeFeatureMask
from bscontroller.linklayer.iso_service import IsoService
from bscontroller.linklayer.power_control import (
    MAX_COMPENSATION,
    compensated_power,
)
from bscontroller.linklayer.state import Role
from bscontroller.linklayer.subrating import SubrateRequest

if TYPE_CHECKING:
    from bscontroller.address import Address
    from bscontroller.linklayer.iso_service import BigCommands, CigCommands
    from bscontroller.linklayer.link import RadioLink

SUCCESS = ErrorCode.SUCCESS
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
DISALLOWED = ErrorCode.COMMAND_DISALLOWED_ERROR


class LinkLayerService:
    """LL control operations; live state is committed here before upper-layer
    notification.
    """

    def __init__(
        self,
        link: RadioLink,
        address: Address,
        scan_interval_us: int,
        scan_window_us: int,
    ):
        self.link = link
        # Discovery derives its default scan parameters from the public address.
        self.link.public_address = AddressSnapshot(address)
        self.advertising = AdvertisingService(link)
        self.discovery = DiscoveryService(link, scan_interval_us, scan_window_us)
        self.connections = ConnectionService(link)
        self.cig: CigCommands = link.roles.cig
        self.big: BigCommands = link.roles.broadcast
        self.iso = IsoService(link)
        self.privacy = link.privacy
        self.decision = link.decision
        self._reset_default_phys()

    def _reset_default_phys(self) -> None:
        self.link.default_tx_phys = self.link.default_rx_phys = (
            CONTROLLER_SUPPORTED_PHY_MASK
        )

    @property
    def features(self) -> int:
        return self.link.features

    def set_host_feature(self, bit: int, value: int) -> int:
        """Set a Host-controlled bit (Core Vol 4, Part E, 7.8.115)."""
        controller_features = {
            LeFeature.CONNECTED_ISOCHRONOUS_STREAM: (
                LeFeatureMask.CONNECTED_ISOCHRONOUS_STREAM_CENTRAL
                | LeFeatureMask.CONNECTED_ISOCHRONOUS_STREAM_PERIPHERAL
            ),
            LeFeature.CONNECTION_SUBRATING_HOST_SUPPORT: (
                LeFeatureMask.CONNECTION_SUBRATING
            ),
            LeFeature.ADVERTISING_CODING_SELECTION_HOST_SUPPORT: (
                LeFeatureMask.ADVERTISING_CODING_SELECTION
            ),
            LeFeature.CHANNEL_SOUNDING_HOST_SUPPORT: LeFeatureMask.CHANNEL_SOUNDING,
            LeFeature.SHORTER_CONNECTION_INTERVALS_HOST_SUPPORT: (
                LeFeatureMask.SHORTER_CONNECTION_INTERVALS
            ),
        }
        if value not in (0, 1):
            return INVALID
        if bit not in controller_features or (
            value and not self.features & controller_features[bit]
        ):
            return ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR
        if self.link.connections:
            return DISALLOWED
        mask = 1 << bit
        self.link.features = self.link.features & ~mask | value * mask
        return SUCCESS

    @property
    def public_address(self) -> Address:
        address = self.link.public_address
        assert address is not None
        return address

    def set_public_address(self, address: Address) -> None:
        snapshot = AddressSnapshot(address)
        self.link.public_address = snapshot
        # A running scan has its own address. Refresh the fallback for its next start.
        self.discovery.refresh_fallback_address(snapshot, random=False)

    @property
    def random_address(self) -> Address | None:
        return self.link.random_address

    def set_random_address(self, address: Address) -> int:
        """Apply the global random fallback while discovery roles are idle.

        Core Vol 4, Part E, 7.8.4 excludes legacy advertising, scanning and
        initiation. Extended sets use their separate per-set addresses.
        Refresh configured scanning too: address assignment may follow the scan
        parameter command and must take effect on its next enable.
        """
        legacy = self.link.advertisers.get(LEGACY_ADVERTISING_HANDLE)
        if (
            legacy is not None
            and legacy.enabled
            or self.link.scan is not None
            or self.link.initiating is not None
        ):
            return DISALLOWED
        self.discovery.refresh_fallback_address(AddressSnapshot(address), random=True)
        self.link.random_address = AddressSnapshot(address)
        return SUCCESS

    @property
    def now_us(self) -> int:
        return self.link.now_us

    @property
    def host_channel_map(self) -> int:
        return self.link.roles.host_channel_map

    def random_bytes(self, length: int) -> bytes:
        return self.link.random.randbytes(length)

    def default_data_length(self) -> tuple[int, int]:
        return self.link.default_tx_octets, self.link.default_tx_time

    def reset(self) -> None:
        self.link.reset()
        self.discovery.reset()
        self._reset_default_phys()

    def set_default_phys(self, tx: int, rx: int) -> None:
        self.link.default_tx_phys, self.link.default_rx_phys = tx, rx

    def classify_channels(self, value: int) -> int:
        self.link.roles.host_channel_map = value
        for connection in self.link.connections.values():
            if connection.role == Role.CENTRAL:
                connection.controls.request_channel_map(value)
        self.link.roles.advertising.update_periodic_channel_maps(value)
        self.link.roles.broadcast.update_channel_map(value)
        return SUCCESS

    def set_default_data_length(self, octets: int, time_us: int) -> None:
        self.link.default_tx_octets, self.link.default_tx_time = octets, time_us

    def modify_sleep_clock_accuracy(self, action: int) -> int:
        if action not in (0, 1):
            return INVALID
        target = LL_SCA_MAX if action == 0 else LL_SCA_500_PPM
        if target == self.link.sleep_clock_accuracy:
            return ErrorCode.LIMIT_REACHED_ERROR
        connections = self.link.connections
        if not self.link.can_change_sleep_clock_accuracy:
            return ErrorCode.CONTROLLER_BUSY_ERROR
        if not connections:
            self.link.sleep_clock_accuracy = target
            return SUCCESS
        connection = next(iter(connections.values()))
        clock = connection.controls.clock_accuracy
        if (
            not connection.established
            or clock.pending
            or connection.llcp.has_pending('clock_accuracy')
        ):
            return ErrorCode.CONTROLLER_BUSY_ERROR
        if action == 1 and not clock.peer_supports_update:
            return DISALLOWED
        clock.queue_change(target)
        return SUCCESS

    def read_rf_path_compensation(self) -> tuple[int, int]:
        return self.link.rf_tx_path_compensation, self.link.rf_rx_path_compensation

    def set_rf_path_compensation(self, tx: int, rx: int) -> int:
        if max(abs(tx), abs(rx)) > MAX_COMPENSATION:
            return INVALID
        self.link.rf_tx_path_compensation = tx
        self.link.rf_rx_path_compensation = rx
        return SUCCESS

    def radiative_transmit_power(self, dbm: int) -> int:
        return self.link.radiative_transmit_power(dbm)

    def advertising_transmit_power(self, requested_dbm: int) -> int:
        # Round the output down so the selected radiated level stays within the limit.
        output = (10 * requested_dbm - self.link.rf_tx_path_compensation) // 10
        return compensated_power(output, 0)

    def reported_rssi(self, dbm: float) -> int:
        return self.link.reported_rssi(dbm)

    def set_default_subrate(
        self, minimum: int, maximum: int, latency: int, continuation: int, timeout: int
    ) -> int:
        request = SubrateRequest(minimum, maximum, latency, continuation, timeout)
        if not request.valid_host_parameters:
            return INVALID
        self.link.default_subrate = request
        return SUCCESS

    def set_default_rate(self, parameters: ConnectionRateParameters) -> int:
        if not parameters.valid:
            return INVALID
        if parameters.connection_interval_max < MIN_RATE_INTERVAL:
            return ErrorCode.UNSUPPORTED_LMP_OR_LL_PARAMETER_VALUE_ERROR
        self.link.default_rate = parameters
        return SUCCESS
