# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Scan, advertising, periodic sync, and PAwR event reporting and filter state."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from bscontroller import hci
from bscontroller.hci import (
    HCI_EVENT_PARAMETER_SIZE_MAX,
    HCI_LE_ADV_COMPLETED_EVENTS_MAX,
    HCI_LE_EXT_ADV_REPORT_DATA_SIZE_MAX,
    HCI_LE_EXT_ADV_REPORT_DATA_STATUS_MASK,
    HCI_LE_EXT_ADV_REPORT_DATA_STATUS_SHIFT,
    HCI_LE_EXT_ADV_REPORT_DATA_STATUS_VALUE_MASK,
    HCI_LE_EXT_ADV_REPORT_LEGACY_PROPERTIES_MASK,
    HCI_LE_PERIODIC_REPORT_CTE_NONE,
    HCI_LE_PERIODIC_REPORT_DATA_SIZE_MAX,
    HCI_LE_PERIODIC_REPORT_V2_DATA_SIZE_MAX,
    HCI_LE_RESPONSE_REPORT_OVERHEAD_SIZE,
    HCI_LE_RESPONSE_REPORT_RESPONSE_SIZE,
    HCI_LE_RESPONSE_REPORT_RESPONSES_MAX,
    HCI_LE_SCAN_DUPLICATES_RESET_EACH_PERIOD,
)
from bscontroller.hci.records import ScanDuplicateFilter
from bscontroller.linklayer import LEGACY_ADVERTISING_HANDLE
from bscontroller.linklayer.api import AdvertisingTermination, PeriodicSyncSnapshot
from bscontroller.linklayer.state import AdvertisingProperties, DataStatus
from bscontroller.radio.base import PHY_CODED_S2_FACTOR, Phy

if TYPE_CHECKING:
    from bscontroller.hci.acl_events import AclEventReporter
    from bscontroller.hci.controller import Controller
    from bscontroller.hci.event_emitter import EventEmitter
    from bscontroller.linklayer.service import LinkLayerService

SUCCESS = hci.HCI_ErrorCode.SUCCESS
ReportFlags = hci.HCI_LE_Extended_Advertising_Report_Event.EventType
AdvertisingReport = hci.HCI_LE_Extended_Advertising_Report_Event
PeriodicReportV2 = hci.HCI_LE_Periodic_Advertising_Report_V2_Event
ResponseReport = hci.HCI_LE_Periodic_Advertising_Response_Report_Event


class ScanEventReporter:
    """Own scan duplicate filtering and translate discovery/advertising events."""

    def __init__(
        self,
        controller: Controller,
        emitter: EventEmitter,
        acl_events: AclEventReporter,
        ll_provider: Callable[[], LinkLayerService],
    ):
        self.controller = controller
        self._emitter = emitter
        self._acl_events = acl_events
        self._ll = ll_provider
        self.duplicate_filter: ScanDuplicateFilter | None = None

    def reset(self) -> None:
        self.duplicate_filter = None

    def configure_duplicate_filter(self, *, enable: bool, duplicates: int) -> None:
        reset_each_period = duplicates == HCI_LE_SCAN_DUPLICATES_RESET_EACH_PERIOD
        if not enable or not duplicates:
            self.duplicate_filter = None
        elif (
            self.duplicate_filter is None
            or self.duplicate_filter.reset_each_period != reset_each_period
        ):
            self.duplicate_filter = ScanDuplicateFilter(
                capacity=self.controller.config.max_scan_duplicate_entries,
                reset_each_period=reset_each_period,
            )
        else:
            self.duplicate_filter.on_scan_period()

    def on_scan_timeout(self) -> None:
        self.duplicate_filter = None
        self._emitter.emit(hci.HCI_LE_Scan_Timeout_Event())

    def on_scan_period(self) -> None:
        if self.duplicate_filter is not None:
            self.duplicate_filter.on_scan_period()

    def _advertising_rssi(self, rssi: float | None) -> int:
        return (
            self._ll().reported_rssi(rssi)
            if rssi is not None
            else AdvertisingReport.RSSI_NOT_AVAILABLE
        )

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
    ) -> None:
        """Convert an LL report into filtered, size-bounded Host events.

        See Bluetooth Core 6.3, Vol 4, Part E, 7.7.65.2 and 7.7.65.13.
        """
        ll = self._ll()
        extended = ll.discovery.active_scan_extended
        if extended is None:
            return
        properties = report.properties
        if extended:
            report_code = hci.HCI_LE_EXTENDED_ADVERTISING_REPORT_EVENT
        elif not properties & AdvertisingProperties.LEGACY_ADVERTISING_PDU_USED:
            return
        elif (
            target is not None
            and target.address_type == hci.AddressType.UNABLE_TO_RESOLVE
        ):
            report_code = hci.HCI_LE_DIRECTED_ADVERTISING_REPORT_EVENT
        else:
            report_code = hci.HCI_LE_ADVERTISING_REPORT_EVENT
        if not self._emitter.host_receives_le_event(report_code):
            return
        # Filter the logical report before splitting it into HCI fragments.
        if self.duplicate_filter is not None and self.duplicate_filter.is_duplicate(
            address, sid, report, data
        ):
            return
        event_type = self._encode_event_type(properties, report.data_status)
        rssi_value = self._advertising_rssi(rssi)
        if report_code == hci.HCI_LE_DIRECTED_ADVERTISING_REPORT_EVENT:
            self._emit_directed_report(address, target, rssi_value)
        elif report_code == hci.HCI_LE_EXTENDED_ADVERTISING_REPORT_EVENT:
            self._emit_extended_report(
                ll,
                event_type,
                address,
                data,
                rssi_value,
                report,
                sid,
                interval,
                tx_power,
                target=target,
                primary_phy=primary_phy,
                secondary_phy=secondary_phy,
            )
        else:
            self._emit_legacy_report(event_type, address, data, rssi_value)

    @staticmethod
    def _encode_event_type(properties: int, data_status: int) -> int:
        # Map LL receive properties to Vol 4, Part E event encoding here.
        return (
            sum(
                int(wire_flag)
                for ll_flag, wire_flag in (
                    (
                        AdvertisingProperties.CONNECTABLE_ADVERTISING,
                        ReportFlags.CONNECTABLE_ADVERTISING,
                    ),
                    (
                        AdvertisingProperties.SCANNABLE_ADVERTISING,
                        ReportFlags.SCANNABLE_ADVERTISING,
                    ),
                    (
                        AdvertisingProperties.DIRECTED_ADVERTISING,
                        ReportFlags.DIRECTED_ADVERTISING,
                    ),
                    (AdvertisingProperties.SCAN_RESPONSE, ReportFlags.SCAN_RESPONSE),
                    (
                        AdvertisingProperties.LEGACY_ADVERTISING_PDU_USED,
                        ReportFlags.LEGACY_ADVERTISING_PDU_USED,
                    ),
                )
                if properties & ll_flag
            )
            | int(data_status) << HCI_LE_EXT_ADV_REPORT_DATA_STATUS_SHIFT
        )

    def _emit_directed_report(self, address, target, rssi: int) -> None:
        # 7.7.65.11 uses a dedicated legacy event for an unresolved RPA
        # TargetA; its Direct_Address_Type is Random, not the extended
        # report's 0xFE "unable to resolve" metadata value.
        self._emitter.emit(
            hci.HCI_LE_Directed_Advertising_Report_Event(
                [
                    hci.HCI_LE_Directed_Advertising_Report_Event.Report(
                        event_type=hci.HCI_LE_Advertising_Report_Event.EventType.ADV_DIRECT_IND,
                        address_type=address.address_type,
                        address=address,
                        direct_address_type=hci.AddressType.RANDOM_DEVICE,
                        direct_address=hci.Address(
                            bytes(target), hci.AddressType.RANDOM_DEVICE
                        ),
                        rssi=rssi,
                    )
                ]
            )
        )

    def _emit_extended_report(
        self,
        ll: LinkLayerService,
        event_type: int,
        address,
        data,
        rssi: int,
        report,
        sid,
        interval,
        tx_power,
        *,
        target,
        primary_phy,
        secondary_phy,
    ) -> None:
        sid = sid if sid is not None else AdvertisingReport.NO_ADI_FIELD_PROVIDED
        tx_power = (
            tx_power
            if tx_power is not None
            else AdvertisingReport.TX_POWER_INFORMATION_NOT_AVAILABLE
        )
        if ll.features & hci.LeFeatureMask.ADVERTISING_CODING_SELECTION_HOST_SUPPORT:
            if (
                primary_phy == Phy.LE_CODED
                and report.primary_coding == PHY_CODED_S2_FACTOR
            ):
                primary_phy = AdvertisingReport.LE_CODED_S2
            if (
                secondary_phy == Phy.LE_CODED
                and report.secondary_coding == PHY_CODED_S2_FACTOR
            ):
                secondary_phy = AdvertisingReport.LE_CODED_S2
        for offset in range(0, max(1, len(data)), HCI_LE_EXT_ADV_REPORT_DATA_SIZE_MAX):
            fragment = data[offset : offset + HCI_LE_EXT_ADV_REPORT_DATA_SIZE_MAX]
            # Intermediate HCI fragments advertise "more to come". The final
            # fragment preserves LL's complete/truncated status, including empty
            # data.
            status = (
                AdvertisingReport.DATA_INCOMPLETE_MORE_TO_COME
                if offset + HCI_LE_EXT_ADV_REPORT_DATA_SIZE_MAX < len(data)
                else (event_type >> HCI_LE_EXT_ADV_REPORT_DATA_STATUS_SHIFT)
                & HCI_LE_EXT_ADV_REPORT_DATA_STATUS_VALUE_MASK
            )
            self._emitter.emit(
                hci.HCI_LE_Extended_Advertising_Report_Event(
                    [
                        hci.HCI_LE_Extended_Advertising_Report_Event.Report(
                            event_type=(
                                event_type & ~HCI_LE_EXT_ADV_REPORT_DATA_STATUS_MASK
                            )
                            | status << HCI_LE_EXT_ADV_REPORT_DATA_STATUS_SHIFT,
                            address_type=address.address_type,
                            address=address,
                            primary_phy=primary_phy,
                            secondary_phy=(
                                0
                                if event_type & ReportFlags.LEGACY_ADVERTISING_PDU_USED
                                else secondary_phy
                            ),
                            advertising_sid=sid,
                            tx_power=tx_power,
                            rssi=rssi,
                            periodic_advertising_interval=interval,
                            direct_address_type=target.address_type if target else 0,
                            direct_address=target or hci.Address.ANY,
                            data=fragment,
                        )
                    ]
                )
            )

    def _emit_legacy_report(self, event_type: int, address, data, rssi: int) -> None:
        # Legacy reports cannot represent extended PDUs or their PHY/SID fields.
        legacy_type = (
            hci.HCI_LE_Advertising_Report_Event.EventType.SCAN_RSP
            if event_type & ReportFlags.SCAN_RESPONSE
            else AdvertisingReport.LEGACY_PDU_TYPE_MAP[
                event_type & HCI_LE_EXT_ADV_REPORT_LEGACY_PROPERTIES_MASK
            ]
        )
        self._emitter.emit(
            hci.HCI_LE_Advertising_Report_Event(
                [
                    hci.HCI_LE_Advertising_Report_Event.Report(
                        event_type=legacy_type,
                        address_type=address.address_type,
                        address=address,
                        data=data,
                        rssi=rssi,
                    )
                ]
            )
        )

    def on_advertising_ended(self, item: AdvertisingTermination, status) -> None:
        """LE Advertising Set Terminated, or legacy completion (Vol 4, Part E,
        7.7.65.18).
        """
        handle = item.handle
        if handle == LEGACY_ADVERTISING_HANDLE:
            self._emitter.emit(
                self._acl_events.connection_complete_event(
                    status=status,
                    connection_handle=0,
                    role=hci.Role.PERIPHERAL,
                    peer_address_type=item.target.address_type if item.target else 0,
                    peer_address=item.target or hci.Address.ANY,
                    connection_interval=0,
                    peripheral_latency=0,
                    supervision_timeout=0,
                    central_clock_accuracy=0,
                )
            )
        else:
            self._emitter.emit(
                hci.HCI_LE_Advertising_Set_Terminated_Event(
                    status=status,
                    advertising_handle=handle,
                    connection_handle=0,
                    num_completed_extended_advertising_events=min(
                        HCI_LE_ADV_COMPLETED_EVENTS_MAX, item.completed_events
                    ),
                )
            )

    def on_monitored_advertiser(self, address, condition) -> None:
        """LE Monitored Advertisers Report (Vol 4, Part E, 7.7.65.47)."""
        self._emitter.emit(
            hci.HCI_LE_Monitored_Advertisers_Report_Event(
                address.address_type, address, condition
            )
        )

    def on_scan_request(self, handle: int, peer) -> None:
        self._emitter.emit(
            hci.HCI_LE_Scan_Request_Received_Event(
                advertising_handle=handle,
                scanner_address_type=peer.address_type,
                scanner_address=peer,
            )
        )

    def on_sync_established(self, sync: PeriodicSyncSnapshot, status) -> None:
        """LE Periodic Advertising Sync Established [v2] or [v1], the newest one
        unmasked (Vol 4, Part E, 7.7.65.14). A failure reports Sync_Handle zero.
        """
        parameters = dict(
            status=status,
            sync_handle=sync.handle if status == SUCCESS else 0,
            advertising_sid=sync.sid,
            advertiser_address_type=sync.address.address_type,
            advertiser_address=sync.address,
            advertiser_phy=sync.phy,
            periodic_advertising_interval=sync.interval,
            advertiser_clock_accuracy=sync.sca,
        )
        event_type = self._emitter.le_event_version(
            hci.HCI_LE_Periodic_Advertising_Sync_Established_V2_Event,
            hci.HCI_LE_Periodic_Advertising_Sync_Established_Event,
        )
        if event_type is not None:
            if event_type is hci.HCI_LE_Periodic_Advertising_Sync_Established_V2_Event:
                parameters.update(self._pawr_timing(sync))
            self._emitter.emit(event_type(**parameters))

    @staticmethod
    def _pawr_timing(sync: PeriodicSyncSnapshot) -> dict[str, int]:
        """[v2] PAwR fields; zero for a train without responses."""
        timing = sync.pawr
        return dict(
            num_subevents=timing.num_subevents if timing else 0,
            subevent_interval=timing.subevent_interval if timing else 0,
            response_slot_delay=timing.response_slot_delay if timing else 0,
            response_slot_spacing=timing.response_slot_spacing if timing else 0,
        )

    def on_sync_transfer_received(self, sync: PeriodicSyncSnapshot, status) -> None:
        """LE Periodic Advertising Sync Transfer Received [v2] or [v1], the newest
        one unmasked (Vol 4, Part E, 7.7.65.24). As for Sync Established, a
        failure reports Sync_Handle zero.
        """
        parameters = dict(
            status=status,
            connection_handle=sync.connection_handle,
            service_data=sync.service_data,
            sync_handle=sync.handle if status == SUCCESS else 0,
            advertising_sid=sync.sid,
            advertiser_address_type=sync.address.address_type,
            advertiser_address=sync.address,
            advertiser_phy=sync.phy,
            periodic_advertising_interval=sync.interval,
            advertiser_clock_accuracy=sync.sca,
        )
        event_type = self._emitter.le_event_version(
            hci.HCI_LE_Periodic_Advertising_Sync_Transfer_Received_V2_Event,
            hci.HCI_LE_Periodic_Advertising_Sync_Transfer_Received_Event,
        )
        if event_type is not None:
            if (
                event_type
                is hci.HCI_LE_Periodic_Advertising_Sync_Transfer_Received_V2_Event
            ):
                parameters.update(self._pawr_timing(sync))
            self._emitter.emit(event_type(**parameters))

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
    ) -> None:
        """LE Periodic Advertising Report [v2] or [v1], fragmented by Data_Status
        (Vol 4, Part E, 7.7.65.15).

        [v2] adds the event counter and subevent, and reports a PAwR subevent
        listened to in vain; [v1] can represent neither.
        """
        event_type = self._emitter.le_event_version(
            PeriodicReportV2, hci.HCI_LE_Periodic_Advertising_Report_Event
        )
        if event_type is None:
            return
        v2 = event_type is PeriodicReportV2
        if not v2 and data_status == DataStatus.RECEIVE_FAILED:
            return
        tx_power = (
            tx_power
            if tx_power is not None
            else AdvertisingReport.TX_POWER_INFORMATION_NOT_AVAILABLE
        )
        rssi = self._advertising_rssi(rssi)
        size = (
            HCI_LE_PERIODIC_REPORT_V2_DATA_SIZE_MAX
            if v2
            else HCI_LE_PERIODIC_REPORT_DATA_SIZE_MAX
        )
        for offset in range(0, max(1, len(data)), size):
            parameters = dict(
                sync_handle=sync.handle,
                tx_power=tx_power,
                rssi=rssi,
                cte_type=HCI_LE_PERIODIC_REPORT_CTE_NONE,
                data_status=(
                    AdvertisingReport.DATA_INCOMPLETE_MORE_TO_COME
                    if offset + size < len(data)
                    else data_status
                ),
                data=data[offset : offset + size],
            )
            if v2:
                parameters.update(
                    periodic_event_counter=counter,
                    subevent=PeriodicReportV2.NO_SUBEVENT
                    if subevent is None
                    else subevent,
                )
            self._emitter.emit(event_type(**parameters))

    def on_subevent_data_request(self, handle: int, start, count) -> None:
        """LE Periodic Advertising Subevent Data Request (Vol 4, Part E, 7.7.65.36)."""
        self._emitter.emit(
            hci.HCI_LE_Periodic_Advertising_Subevent_Data_Request_Event(
                advertising_handle=handle,
                subevent_start=start,
                subevent_data_count=count,
            )
        )

    def on_response_report(self, handle: int, subevent, transmitted, responses) -> None:
        """LE Periodic Advertising Response Report, one per requested slot (Vol 4,
        Part E, 7.7.65.37).

        Responses share an event while its parameters fit; a longer response is
        split, with "more data to come" before its last part.
        """
        reports = []
        for response in responses:
            if response.data is None:
                reports.append((response, b'', ResponseReport.DATA_RECEIVE_FAILED))
                continue
            data = response.data
            size = (
                HCI_EVENT_PARAMETER_SIZE_MAX
                - HCI_LE_RESPONSE_REPORT_OVERHEAD_SIZE
                - HCI_LE_RESPONSE_REPORT_RESPONSE_SIZE
            )
            for offset in range(0, max(1, len(data)), size):
                reports.append(
                    (
                        response,
                        data[offset : offset + size],
                        AdvertisingReport.DATA_INCOMPLETE_MORE_TO_COME
                        if offset + size < len(data)
                        else AdvertisingReport.DATA_COMPLETE,
                    )
                )
        batch: list = []
        used = HCI_LE_RESPONSE_REPORT_OVERHEAD_SIZE
        for response, data, status in reports:
            needed = HCI_LE_RESPONSE_REPORT_RESPONSE_SIZE + len(data)
            if batch and (
                used + needed > HCI_EVENT_PARAMETER_SIZE_MAX
                or len(batch) == HCI_LE_RESPONSE_REPORT_RESPONSES_MAX
            ):
                self._response_report(handle, subevent, transmitted, batch)
                batch, used = [], HCI_LE_RESPONSE_REPORT_OVERHEAD_SIZE
            batch.append(
                ResponseReport.Response(
                    tx_power=(
                        response.tx_power
                        if response.tx_power is not None
                        else AdvertisingReport.TX_POWER_INFORMATION_NOT_AVAILABLE
                    ),
                    rssi=self._advertising_rssi(
                        response.rssi if response.data is not None else None
                    ),
                    cte_type=HCI_LE_PERIODIC_REPORT_CTE_NONE,
                    response_slot=response.slot,
                    data_status=status,
                    data=data,
                )
            )
            used += needed
        if batch:
            self._response_report(handle, subevent, transmitted, batch)

    def _response_report(self, handle: int, subevent, transmitted, responses) -> None:
        self._emitter.emit(
            ResponseReport(
                advertising_handle=handle,
                subevent=subevent,
                tx_status=0 if transmitted else ResponseReport.TX_FAILED,
                responses=responses,
            )
        )

    def on_sync_lost(self, sync: PeriodicSyncSnapshot) -> None:
        self._emitter.emit(
            hci.HCI_LE_Periodic_Advertising_Sync_Lost_Event(sync_handle=sync.handle)
        )
