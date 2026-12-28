# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BIG Synchronized Receiver (RX) role (Core Vol 6, Part B, 4.4.6)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bscontroller.errors import ErrorCode
from bscontroller.linklayer.api import BigSyncConfig
from bscontroller.linklayer.big_parameters import isoal_parameters
from bscontroller.linklayer.bis import BIG_INFO_AD_TYPE, BigInfo
from bscontroller.linklayer.isoal import IsoPdu
from bscontroller.linklayer.parameters import valid_channel_map
from bscontroller.linklayer.pawr import acad_structures
from bscontroller.linklayer.timing import LL_INSTANT_PAST_THRESHOLD, counter_distance

if TYPE_CHECKING:
    from bscontroller.linklayer.broadcast import Big, BroadcastManager
    from bscontroller.linklayer.discovery import PeriodicSync

SUCCESS = ErrorCode.SUCCESS
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
DISALLOWED = ErrorCode.COMMAND_DISALLOWED_ERROR
UNSUPPORTED = ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR
UNKNOWN_ADV = ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR
UNKNOWN = ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR
LIMITED = ErrorCode.CONNECTION_REJECTED_DUE_TO_LIMITED_RESOURCES_ERROR

# Establishment and minimum synchronization timeout (Vol 6, B, 4.4.5.2).
BIG_SYNC_EVENTS = 6


class BigReceiver:
    """Own BIG sync acquisition, RX quality, BIGInfo observation, and control RX."""

    def __init__(self, manager: BroadcastManager):
        self._manager = manager

    def iso_link_quality(self, handle: int) -> tuple[int, tuple[int, ...]]:
        for group in self._manager.groups.values():
            if (
                group.transmit
                or not group.reported
                or handle not in group.stream_handles
            ):
                continue
            bis = group.numbers[group.stream_handles.index(handle)]
            counters = group.rx_quality[bis]
            return SUCCESS, (
                0,
                0,
                0,
                0,
                counters.crc_errors & 0xFFFFFFFF,
                counters.unreceived & 0xFFFFFFFF,
                0,
            )
        return UNKNOWN, (0,) * 7

    def synchronize(self, config: BigSyncConfig) -> int:
        from bscontroller.linklayer.broadcast import Big

        manager = self._manager
        if config.handle in manager.groups:
            return DISALLOWED
        sync = manager.find_sync(config.sync_handle)
        if sync is None:
            return UNKNOWN_ADV
        if any(
            group.sync is not None
            and (
                not group.reported
                or (group.sync.address, group.sync.sid) == (sync.address, sync.sid)
            )
            for group in manager.groups.values()
        ):
            return DISALLOWED
        if not (
            0 <= config.handle <= 0xEF
            and config.encryption in (0, 1)
            and len(config.broadcast_code) == 16
            and 0 <= config.mse <= 31
            and 10 <= config.timeout <= 0x4000
            and 1 <= len(config.bis) <= 31
            and all(1 <= n <= 31 for n in config.bis)
            and tuple(sorted(set(config.bis))) == config.bis
        ):
            return INVALID
        if not manager.has_capacity(len(config.bis)):
            return LIMITED
        group = Big(
            config.handle,
            None,
            manager.allocate_handles(len(config.bis)),
            config.bis,
            0,
            False,
            sync_config=config,
            sync=sync,
        )
        manager.groups[group.handle] = group
        # Acquire in a due operation so the command's Status precedes all
        # completion events, including errors inferred from an already
        # received BIGInfo.
        return SUCCESS

    def observed_info(
        self, sync: PeriodicSync, acad: bytes, packet_start_us: int
    ) -> None:
        manager = self._manager
        if manager.find_sync(sync.handle) is not sync:
            return
        sync.big_info = None
        try:
            structures = acad_structures(acad)
        except ValueError:
            return
        for kind, data in structures:
            if kind != BIG_INFO_AD_TYPE:
                continue
            try:
                info = BigInfo.decode(data)
            except ValueError:
                continue
            sync.big_info = info, packet_start_us
            manager.listener.on_big_info(sync.handle, info)

    async def acquire(self, group: Big) -> None:
        """Start receiving the BIG that the received BIGInfo describes."""
        from bscontroller.linklayer.broadcast import BisRxQuality

        manager = self._manager
        config = group.sync_config
        sync = group.sync
        assert config is not None and sync is not None and sync.big_info is not None
        info, start_us = sync.big_info
        if max(group.numbers) > info.num_bis:
            manager.close(group, UNSUPPORTED)
            return
        if config.mse and config.mse < info.bn:
            manager.close(group, INVALID)
            return
        if info.encrypted != bool(config.encryption):
            manager.close(group, ErrorCode.ENCRYPTION_MODE_NOT_ACCEPTABLE_ERROR)
            return
        try:
            parameters = isoal_parameters(info)
            supported = (
                not (info.framed and info.framing_mode)
                and info.transport_latency_us <= 0xFFFFFF
            )
            if not supported:
                raise ValueError('unsupported BIGInfo')
        except ValueError:
            manager.close(group, ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR)
            return
        group.info = info
        group.rx_quality = {number: BisRxQuality() for number in group.numbers}
        group.counter = info.payload_count // info.bn
        group.next_us = start_us + info.offset_us
        group.widening_us = 300 if info.offset_us >= 491460 else 30
        group.last_rx_us = start_us
        if sync.info is not None:
            group.sca = sync.info.sca
        while group.next_us + info.duration_us < manager.radio.now_us:
            group.next_us += info.interval_us
            group.counter += 1
        delay = info.sync_delay_us + (
            info.interval_us + info.sdu_interval_us if info.framed else 0
        )
        for handle in group.stream_handles:
            manager.iso.add(handle, False, parameters, synchronization_delay_us=delay)
        manager.init_ciphers(group, config.broadcast_code)

    def terminate_sync(self, handle: int) -> int:
        manager = self._manager
        group = manager.groups.get(handle)
        if group is None:
            return UNKNOWN_ADV
        if group.transmit:
            return DISALLOWED
        pending = not group.reported
        snapshot = group.snapshot()
        manager.release(group)
        if pending:
            manager.listener.on_big_synchronized(
                snapshot, ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR
            )
        return SUCCESS

    def listening(self, group: Big) -> None:
        if not group.reported and group.last_acquisition_event is None:
            group.last_acquisition_event = group.counter + BIG_SYNC_EVENTS - 1

    def received(self, group: Big, start_us: int, offset_us: int) -> None:
        """Commit a valid data PDU, including the first synchronization."""
        info, config = group.info, group.sync_config
        assert info is not None and config is not None
        group.last_rx_us = start_us
        group.next_us = start_us - offset_us
        group.widening_us = 0
        group.deadline_us = start_us + max(
            config.timeout * 10000, BIG_SYNC_EVENTS * info.interval_us
        )
        if not group.reported:
            group.reported = True
            self._manager.listener.on_big_synchronized(group.snapshot(), SUCCESS)

    def complete_event(
        self, group: Big, received: dict[int, list[IsoPdu | None]]
    ) -> bool:
        """Deliver received BIS PDUs or fail acquisition; return whether live."""
        manager = self._manager
        if group.reported:
            for number, handle in zip(group.numbers, group.stream_handles):
                pdus = received[number]
                group.rx_quality[number].unreceived += pdus.count(None)
                manager.iso.get_stream(handle, False).received(
                    tuple(pdus),
                    group.next_us,
                    group.counter,
                    now_us=manager.radio.now_us,
                )
                if not manager.current(group):
                    return False
        elif (
            group.last_acquisition_event is not None
            and group.counter >= group.last_acquisition_event
        ):
            manager.close(group, ErrorCode.CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR)
            return False
        return True

    def mic_failure(self, group: Big) -> None:
        self._manager.close(
            group, ErrorCode.CONNECTION_TERMINATED_DUE_TO_MIC_FAILURE_ERROR
        )

    def crc_error(self, group: Big, number: int) -> None:
        group.rx_quality[number].crc_errors += 1

    def control_received(self, group: Big, payload: bytes, cssn: int) -> None:
        from bscontroller.linklayer.broadcast import BigControl

        if not payload or cssn == group.received_cssn:
            return
        opcode = payload[0]
        if (
            opcode == 0
            and len(payload) == 8
            and valid_channel_map(int.from_bytes(payload[1:6], 'little'))
        ) or (opcode == 1 and len(payload) == 4):
            distance = counter_distance(
                int.from_bytes(payload[-2:], 'little'), group.counter
            )
            if distance >= LL_INSTANT_PAST_THRESHOLD:
                return
            group.control = BigControl(
                payload,
                group.counter + distance,
                channel_map=int.from_bytes(payload[1:6], 'little')
                if opcode == 0
                else None,
                reason=payload[1] if opcode == 1 else None,
            )
            group.received_cssn = cssn

    def expire(self) -> None:
        manager = self._manager
        for group in tuple(manager.groups.values()):
            if (
                group.deadline_us is not None
                and manager.radio.now_us >= group.deadline_us
            ):
                manager.close(
                    group,
                    ErrorCode.CONNECTION_TIMEOUT_ERROR
                    if group.reported
                    else ErrorCode.CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR,
                )

    def release(self, group: Big) -> None:
        if group.sync is not None:
            group.sync.big_info = None
