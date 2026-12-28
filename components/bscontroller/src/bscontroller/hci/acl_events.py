# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""ACL connection, security, LLCP, and data flow event reporting and state."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from bscontroller import hci
from bscontroller.hci import (
    HCI_LE_ADV_COMPLETED_EVENTS_MAX,
    HCI_LE_NO_ADVERTISING_HANDLE,
    HCI_LE_NO_SYNC_HANDLE,
)
from bscontroller.hci.buffers import DataBuffers
from bscontroller.hci.host_flow import HostDataFlow
from bscontroller.hci.records import ConnectionRecord
from bscontroller.linklayer import PDU_CONTROL_FEATURE_SET_SIZE
from bscontroller.linklayer.api import ConnectionSnapshot

if TYPE_CHECKING:
    from bscontroller.hci.controller import Controller
    from bscontroller.hci.event_emitter import EventEmitter
    from bscontroller.linklayer.service import LinkLayerService

SUCCESS = hci.HCI_ErrorCode.SUCCESS


class AclEventReporter:
    """Own ACL buffer/flow-control state and translate ACL/LLCP events."""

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
        self.acl_buffers = DataBuffers(
            f'{controller.name} ACL', config.acl_packet_length, config.acl_packet_count
        )
        self.host_flow = HostDataFlow(controller.send_event, config.acl_rx_packet_count)

    def reset(self) -> None:
        self.acl_buffers.reset()
        self.host_flow.reset()
        self.controller.le_connections.clear()

    def connection_complete_event(self, **parameters):
        """The newest connection complete event the Host unmasked: Enhanced [v2],
        Enhanced [v1], then LE Connection Complete (Vol 4, Part E, 7.7.65.1,
        7.7.65.10).
        """
        local_rpa = parameters.pop('local_resolvable_private_address', hci.Address.ANY)
        peer_rpa = parameters.pop('peer_resolvable_private_address', hci.Address.ANY)
        advertising_handle = parameters.pop('advertising_handle', None)
        sync_handle = parameters.pop('sync_handle', None)
        event_type = self._emitter.le_event_version(
            hci.HCI_LE_Enhanced_Connection_Complete_V2_Event,
            hci.HCI_LE_Enhanced_Connection_Complete_Event,
            hci.HCI_LE_Connection_Complete_Event,
        )
        if event_type is None:
            return None
        if event_type is hci.HCI_LE_Enhanced_Connection_Complete_V2_Event:
            return event_type(
                **parameters,
                local_resolvable_private_address=local_rpa,
                peer_resolvable_private_address=peer_rpa,
                advertising_handle=(
                    HCI_LE_NO_ADVERTISING_HANDLE
                    if advertising_handle is None
                    else advertising_handle
                ),
                sync_handle=(
                    HCI_LE_NO_SYNC_HANDLE if sync_handle is None else sync_handle
                ),
            )
        if event_type is hci.HCI_LE_Enhanced_Connection_Complete_Event:
            return event_type(
                **parameters,
                local_resolvable_private_address=local_rpa,
                peer_resolvable_private_address=peer_rpa,
            )
        parameters['peer_address_type'] = (
            hci.AddressType.PUBLIC_DEVICE
            if parameters['peer_address_type']
            in (hci.AddressType.PUBLIC_DEVICE, hci.AddressType.PUBLIC_IDENTITY)
            else hci.AddressType.RANDOM_DEVICE
        )
        return event_type(**parameters)

    def on_long_term_key_request(
        self, connection: ConnectionSnapshot, rand, ediv
    ) -> None:
        self._emitter.emit(
            hci.HCI_LE_Long_Term_Key_Request_Event(connection.handle, rand, ediv)
        )

    def on_encryption_changed(
        self, connection: ConnectionSnapshot, status, refresh
    ) -> None:
        if refresh:
            self._emitter.emit(
                hci.HCI_Encryption_Key_Refresh_Complete_Event(status, connection.handle)
            )
        else:
            self._emitter.emit(
                hci.HCI_Encryption_Change_Event(
                    status,
                    connection.handle,
                    (
                        hci.HCI_Encryption_Change_Event.Enabled.OFF
                        if status
                        else hci.HCI_Encryption_Change_Event.Enabled.E0_OR_AES_CCM
                    ),
                )
            )

    def on_authenticated_payload_timeout(self, connection: ConnectionSnapshot) -> None:
        self._emitter.emit(
            hci.HCI_Authenticated_Payload_Timeout_Expired_Event(connection.handle)
        )

    def on_remote_features(self, connection: ConnectionSnapshot, status) -> None:
        self._emitter.emit(
            hci.HCI_LE_Read_Remote_Features_Complete_Event(
                status=status,
                connection_handle=connection.handle,
                le_features=(connection.peer_features or 0).to_bytes(
                    PDU_CONTROL_FEATURE_SET_SIZE, 'little'
                ),
            )
        )

    def on_peer_sca(
        self, connection: ConnectionSnapshot, status: int, sca: int
    ) -> None:
        """Report the peer's sleep clock accuracy (Core Vol 4, Part E, 7.7.65.31)."""
        self._emitter.emit(
            hci.HCI_LE_Request_Peer_SCA_Complete_Event(status, connection.handle, sca)
        )

    def on_remote_features_all(
        self,
        connection: ConnectionSnapshot,
        status: int,
        maximum: int,
        valid: int,
        features: bytes,
    ) -> None:
        self._emitter.emit(
            hci.HCI_LE_Read_All_Remote_Features_Complete_Event(
                status, connection.handle, maximum, valid, features
            )
        )

    def on_remote_version(self, connection: ConnectionSnapshot, status) -> None:
        version, manufacturer, subversion = connection.peer_version or (0, 0, 0)
        self._emitter.emit(
            hci.HCI_Read_Remote_Version_Information_Complete_Event(
                status, connection.handle, version, manufacturer, subversion
            )
        )

    def on_connection_updated(self, connection: ConnectionSnapshot, status) -> None:
        parameters = connection.parameters
        self._emitter.emit(
            hci.HCI_LE_Connection_Update_Complete_Event(
                status=status,
                connection_handle=connection.handle,
                connection_interval=parameters.interval,
                peripheral_latency=parameters.latency,
                supervision_timeout=parameters.timeout,
            )
        )

    def on_subrate_change(
        self,
        connection: ConnectionSnapshot,
        status: int,
        factor: int,
        latency: int,
        continuation: int,
        timeout: int,
    ) -> None:
        """Report the Subrate Update result (Core Vol 4, Part E, 7.7.65.35)."""
        self._emitter.emit(
            hci.HCI_LE_Subrate_Change_Event(
                status, connection.handle, factor, latency, continuation, timeout
            )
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
        """Report the Connection Rate result (Core Vol 4, Part E, 7.7.65.50)."""
        self._emitter.emit(
            hci.HCI_LE_Connection_Rate_Change_Event(
                status,
                connection.handle,
                interval,
                factor,
                latency,
                continuation,
                timeout,
            )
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
        """Report negotiated frame space (Core Vol 4, Part E, 7.7.65.48)."""
        self._emitter.emit(
            hci.HCI_LE_Frame_Space_Update_Complete_Event(
                status, connection.handle, initiator, space, phys, spacing
            )
        )

    def on_remote_parameters(
        self, connection: ConnectionSnapshot, minimum, maximum, latency, timeout
    ) -> None:
        event = hci.HCI_LE_Remote_Connection_Parameter_Request_Event(
            connection_handle=connection.handle,
            interval_min=minimum,
            interval_max=maximum,
            max_latency=latency,
            timeout=timeout,
        )
        # Vol 6, Part B, 5.1.7.2: a request whose event the Host cannot receive,
        # because of the LE Meta or the subevent mask, is rejected with
        # Unsupported Remote Feature instead of waiting for a Host reply.
        if self._emitter.host_receives_le_event(event.subevent_code):
            self._emitter.emit(event)
        else:
            self._ll().connections.reject_parameters(
                connection.handle, hci.HCI_ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
            )

    def on_phy_updated(self, connection: ConnectionSnapshot, status) -> None:
        self._emitter.emit(
            hci.HCI_LE_PHY_Update_Complete_Event(
                status=status,
                connection_handle=connection.handle,
                tx_phy=connection.tx_phy,
                rx_phy=connection.rx_phy,
            )
        )

    def on_data_length_changed(self, connection: ConnectionSnapshot) -> None:
        lengths = connection.data_lengths
        self._emitter.emit(
            hci.HCI_LE_Data_Length_Change_Event(
                connection_handle=connection.handle,
                max_tx_octets=lengths.tx_octets,
                max_tx_time=lengths.tx_time,
                max_rx_octets=lengths.rx_octets,
                max_rx_time=lengths.rx_time,
            )
        )

    def on_transmit_power_reporting(
        self, connection: ConnectionSnapshot, status, reason, phy, power, flags, delta
    ) -> None:
        """Report local or remote transmit power (Core Vol 4, Part E, 7.7.65.33)."""
        self._emitter.emit(
            hci.HCI_LE_Transmit_Power_Reporting_Event(
                status, connection.handle, reason, phy, power, flags, delta
            )
        )

    def on_path_loss_threshold(
        self, connection: ConnectionSnapshot, path_loss, zone
    ) -> None:
        """Report a path loss zone change (Core Vol 4, Part E, 7.7.65.32)."""
        self._emitter.emit(
            hci.HCI_LE_Path_Loss_Threshold_Event(connection.handle, path_loss, zone)
        )

    def on_connected(self, connection: ConnectionSnapshot) -> None:
        """LE (Enhanced) Connection Complete and Channel Selection Algorithm events (Vol
        4, Part E, 7.7.65.1, 7.7.65.10, 7.7.65.20).
        """
        parameters = connection.parameters
        self.controller.le_connections[connection.handle] = ConnectionRecord(
            self.controller, connection
        )
        self._emitter.emit(
            self.connection_complete_event(
                status=SUCCESS,
                connection_handle=connection.handle,
                role=connection.role,
                peer_address_type=connection.peer.address_type,
                peer_address=connection.peer,
                peer_resolvable_private_address=connection.peer_rpa or hci.Address.ANY,
                local_resolvable_private_address=connection.local_rpa
                or hci.Address.ANY,
                connection_interval=parameters.interval,
                peripheral_latency=parameters.latency,
                supervision_timeout=parameters.timeout,
                central_clock_accuracy=parameters.sca,
                advertising_handle=connection.pawr_advertising_handle,
                sync_handle=connection.pawr_sync_handle,
            )
        )
        if (
            connection.role == hci.Role.CENTRAL
            or connection.advertising_handle is not None
            or connection.pawr_sync_handle is not None
        ):
            self._emitter.emit(
                hci.HCI_LE_Channel_Selection_Algorithm_Event(
                    connection_handle=connection.handle,
                    channel_selection_algorithm=int(connection.csa2),
                )
            )
        if connection.advertising_events is not None:
            self._emitter.emit(
                hci.HCI_LE_Advertising_Set_Terminated_Event(
                    status=SUCCESS,
                    advertising_handle=connection.advertising_handle,
                    connection_handle=connection.handle,
                    num_completed_extended_advertising_events=min(
                        HCI_LE_ADV_COMPLETED_EVENTS_MAX, connection.advertising_events
                    ),
                )
            )

    def on_disconnected(self, connection: ConnectionSnapshot, reason) -> None:
        """Disconnection Complete (Vol 4, Part E, 7.7.5)."""
        self.acl_buffers.release(connection.handle)
        record = self.controller.le_connections.pop(connection.handle, None)
        if record is not None:
            record.disconnected(connection)
        if connection.reported:
            self._emitter.emit(
                hci.HCI_Disconnection_Complete_Event(
                    status=SUCCESS, connection_handle=connection.handle, reason=reason
                )
            )
            # The Host flushes the handle's buffers on this event (4.3).
            self.host_flow.release(connection.handle)
        else:
            self._emitter.emit(
                self.connection_complete_event(
                    status=hci.HCI_ErrorCode.CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR,
                    connection_handle=0,
                    role=connection.role,
                    peer_address_type=connection.peer.address_type,
                    peer_address=connection.peer,
                    connection_interval=0,
                    peripheral_latency=0,
                    supervision_timeout=0,
                    central_clock_accuracy=0,
                )
            )

    def acl_receive_ready(self, handle: int) -> bool:
        return self.host_flow.ready(handle)

    def on_acl_received(self, handle: int, continuation, data) -> None:
        self.host_flow.receive(handle, continuation, data)

    def on_connect_failed(self, peer, status) -> None:
        """An initiation the Link Layer gave up on, such as an unanswered PAwR
        AUX_CONNECT_REQ (Vol 4, Part E, 7.7.65.10).
        """
        self._emitter.emit(
            self.connection_complete_event(
                status=status,
                connection_handle=0,
                role=hci.Role.CENTRAL,
                peer_address_type=peer.address_type,
                peer_address=peer,
                connection_interval=0,
                peripheral_latency=0,
                supervision_timeout=0,
                central_clock_accuracy=0,
            )
        )

    def on_acl_completed(self, handle: int, count: int) -> None:
        """Number Of Completed Packets (Vol 4, Part E, 7.7.19)."""
        self.acl_buffers.complete(handle, count)
        self._emitter.emit(
            hci.HCI_Number_Of_Completed_Packets_Event(
                connection_handles=[handle], num_completed_packets=[count]
            )
        )
