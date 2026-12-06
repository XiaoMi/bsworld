# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Host-facing controls of a reported ACL connection at the LL service boundary."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bscontroller.errors import ErrorCode
from bscontroller.linklayer.api import connection_snapshot
from bscontroller.linklayer.features import FEATURE_MAX_PAGE
from bscontroller.linklayer.frame_space import FrameSpaceRequest
from bscontroller.linklayer.power_control import (
    POWER_UNAVAILABLE,
    PathLossParameters,
    PowerPhy,
)
from bscontroller.linklayer.subrating import SubrateRequest

if TYPE_CHECKING:
    from bscontroller.linklayer.api import ConnectionSnapshot
    from bscontroller.linklayer.connection import Connection
    from bscontroller.linklayer.connection_rate import ConnectionRateParameters
    from bscontroller.linklayer.link import RadioLink

SUCCESS = ErrorCode.SUCCESS
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
DISALLOWED = ErrorCode.COMMAND_DISALLOWED_ERROR


def reported_connection(link: RadioLink, handle: int) -> Connection | None:
    """The connection with this handle, once it has been reported to the Host."""
    connection = link.connections.get(handle)
    return connection if connection and connection.reported else None


class ConnectionService:
    """Resolve a Host connection handle and hand the request to that connection's
    controls or LL Control Procedures.
    """

    def __init__(self, link: RadioLink):
        self.link = link

    def _connection(self, handle: int) -> Connection | None:
        return reported_connection(self.link, handle)

    def connection_snapshot(self, handle: int) -> ConnectionSnapshot | None:
        connection = self._connection(handle)
        return connection_snapshot(connection) if connection is not None else None

    def announced_channel_map(self, handle: int) -> int | None:
        connection = self._connection(handle)
        return connection.controls.announced_channel_map if connection else None

    def request_peer_sca(self, handle: int) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        clock = connection.controls.clock_accuracy
        if not clock.peer_supports_update:
            return ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
        if clock.pending or connection.llcp.has_pending('clock_accuracy'):
            return DISALLOWED
        clock.queue_read()
        return SUCCESS

    def read_local_transmit_power(self, handle: int, phy: int) -> tuple[int, int, int]:
        connection = self._connection(handle)
        if connection is None:
            return (
                ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR,
                POWER_UNAVAILABLE,
                POWER_UNAVAILABLE,
            )
        if not PowerPhy.LE_1M <= phy <= PowerPhy.LE_CODED_S2:
            return (
                ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
                POWER_UNAVAILABLE,
                POWER_UNAVAILABLE,
            )
        return SUCCESS, *connection.controls.power.read_local(PowerPhy(phy))

    def read_remote_transmit_power(self, handle: int, phy: int) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        if not PowerPhy.LE_1M <= phy <= PowerPhy.LE_CODED_S2:
            return ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR
        connection.controls.power.queue_read(PowerPhy(phy))
        return SUCCESS

    def set_path_loss_parameters(
        self,
        handle: int,
        high: int,
        high_hysteresis: int,
        low: int,
        low_hysteresis: int,
        minimum_events: int,
    ) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        parameters = PathLossParameters(
            high, high_hysteresis, low, low_hysteresis, minimum_events
        )
        if not parameters.valid:
            return INVALID
        connection.controls.power.path_loss.configure(parameters)
        return SUCCESS

    def set_path_loss_enabled(self, handle: int, enabled: int) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        if enabled not in (0, 1):
            return INVALID
        monitoring = connection.controls.power.path_loss
        if monitoring.parameters is None:
            return DISALLOWED
        monitoring.set_enabled(bool(enabled))
        return SUCCESS

    def set_transmit_power_reporting(self, handle: int, local: int, remote: int) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        if local not in (0, 1) or remote not in (0, 1):
            return INVALID
        power = connection.controls.power
        power.report_local, power.report_remote = bool(local), bool(remote)
        return SUCCESS

    def request_subrate(
        self,
        handle: int,
        minimum: int,
        maximum: int,
        latency: int,
        continuation: int,
        timeout: int,
    ) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        request = SubrateRequest(minimum, maximum, latency, continuation, timeout)
        if not request.valid_host_parameters or not request.fits_connection(
            connection.parameters.interval_us
        ):
            return INVALID
        return connection.llcp.request_subrate(request)

    def request_connection_rate(
        self, handle: int, parameters: ConnectionRateParameters
    ) -> int:
        connection = self._connection(handle)
        if connection is None or not connection.established:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        if connection.llcp.timing_update_pending:
            return DISALLOWED
        return connection.llcp.request_connection_rate(parameters)

    def request_frame_space(
        self, handle: int, minimum: int, maximum: int, phys: int, spacing: int
    ) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        return connection.llcp.request_frame_space(
            FrameSpaceRequest(minimum, maximum, int(phys), int(spacing))
        )

    def enable_encryption(self, handle: int, rand: bytes, ediv: int, key: bytes) -> int:
        connection = self._connection(handle)
        return (
            connection.llcp.enable_encryption(rand, ediv, key)
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def read_remote_features(self, handle: int, pages: int | None = None) -> int:
        if pages is not None:
            if not 0 <= pages <= FEATURE_MAX_PAGE or not 0 <= handle <= 0x0EFF:
                return ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
            if any(
                item.llcp.all_features_pending
                for item in self.link.connections.values()
            ):
                return DISALLOWED
        connection = self._connection(handle)
        return (
            connection.llcp.read_remote_features(pages)
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def read_remote_version(self, handle: int) -> int:
        connection = self._connection(handle)
        return (
            connection.llcp.read_remote_version()
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def request_phy(self, handle: int, tx: int, rx: int, coding: int) -> int:
        connection = self._connection(handle)
        return (
            connection.llcp.request_phy(tx, rx, coding)
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def request_connection_update(
        self,
        handle: int,
        minimum: int,
        maximum: int,
        latency: int,
        timeout: int,
        *,
        min_ce_length: int = 0,
        max_ce_length: int = 0,
    ) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        if connection.llcp.timing_update_pending:
            return DISALLOWED
        if min_ce_length > max_ce_length:
            return INVALID
        return connection.llcp.request_connection_update(
            minimum, maximum, latency, timeout
        )

    def supply_key(self, handle: int, key: bytes | None) -> int:
        connection = self._connection(handle)
        return (
            connection.llcp.supply_key(key)
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def reply_parameters(
        self, handle: int, minimum: int, maximum: int, latency: int, timeout: int
    ) -> int:
        connection = self._connection(handle)
        return (
            connection.llcp.reply_parameters(minimum, maximum, latency, timeout)
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def reject_parameters(self, handle: int, reason: int) -> int:
        connection = self._connection(handle)
        return (
            connection.llcp.reject_parameters(reason)
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def set_data_length(self, handle: int, octets: int, time_us: int) -> int:
        connection = self._connection(handle)
        return (
            connection.llcp.set_data_length(octets, time_us)
            if connection
            else ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        )

    def authenticated_timeout(self, handle: int) -> tuple[int, int]:
        connection = self._connection(handle)
        if connection is not None:
            return SUCCESS, connection.encryption.auth_timeout_us
        if self.link.roles.iso.contains(handle):
            return DISALLOWED, 0
        return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR, 0

    def set_authenticated_timeout(self, handle: int, timeout_us: int) -> int:
        if self.link.roles.iso.contains(handle):
            return DISALLOWED
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        if not timeout_us:
            return INVALID
        if timeout_us < connection.listening_interval_us:
            return DISALLOWED
        connection.encryption.set_authenticated_timeout(timeout_us)
        return SUCCESS

    def disconnect(self, handle: int, reason: int) -> int:
        connection = self._connection(handle)
        if connection is None:
            return self.link.roles.cig.disconnect(handle, reason)
        connection.terminate(reason)
        return SUCCESS

    def acl_flush_timeout(self, handle: int) -> tuple[int, int]:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR, 0
        return SUCCESS, connection.event.acl_flush_timeout_us

    def set_acl_flush_timeout(self, handle: int, timeout_us: int) -> int:
        connection = self._connection(handle)
        if connection is None:
            return ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
        connection.event.acl_flush_timeout_us = timeout_us
        return SUCCESS

    def send_acl(
        self, handle: int, continuation: bool, data: bytes, *, flushable: bool = False
    ) -> None:
        connection = self._connection(handle)
        if connection is not None:
            connection.enqueue_acl(continuation, data, flushable=flushable)
