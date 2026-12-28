# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BIG Isochronous Broadcaster (TX) role (Core Vol 6, Part B, 4.4.6)."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from bscontroller.errors import ErrorCode
from bscontroller.linklayer import LL_IFS_US, LL_MAFS_US
from bscontroller.linklayer.advertising_event import (
    periodic_time_us,
    required_periodic_interval,
)
from bscontroller.linklayer.api import BigConfig
from bscontroller.linklayer.big_parameters import big_parameters, isoal_parameters
from bscontroller.linklayer.isoal import IsoPdu
from bscontroller.linklayer.scheduler import first_radio_gap
from bscontroller.radio.base import RADIO_SWITCH_TIME_US, Phy, wait_until_us

if TYPE_CHECKING:
    from bscontroller.linklayer.broadcast import Big, BroadcastManager

SUCCESS = ErrorCode.SUCCESS
INVALID = ErrorCode.INVALID_COMMAND_PARAMETERS_ERROR
DISALLOWED = ErrorCode.COMMAND_DISALLOWED_ERROR
UNSUPPORTED = ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR
UNKNOWN_ADV = ErrorCode.UNKNOWN_ADVERTISING_IDENTIFIER_ERROR
LIMITED = ErrorCode.CONNECTION_REJECTED_DUE_TO_LIMITED_RESOURCES_ERROR

# Uncoded scheduling margin beyond T_MAFS: separate PA/BIG receive reservations
# and leave room for periodic data growth. Coded and explicit Test geometry keep
# the compact layout for their longer or Host-controlled subevents.
BIG_PERIODIC_GUARD_US = 2000


class BigBroadcaster:
    """Own BIG broadcaster creation, BIGInfo encoding, control TX, and staging."""

    def __init__(self, manager: BroadcastManager):
        self._manager = manager

    def associated_group(self, advertising_handle: int) -> Big | None:
        return next(
            (
                group
                for group in self._manager.groups.values()
                if group.advertising_handle == advertising_handle
            ),
            None,
        )

    def create(self, config: BigConfig) -> int:
        """Validate and publish atomically; completion follows on the dispatcher."""
        from bscontroller.linklayer.broadcast import Big

        manager = self._manager
        range_error = UNSUPPORTED if config.test is not None else INVALID
        if not 0 <= config.handle <= 0xEF or not 0 <= config.advertising_handle <= 0xEF:
            return range_error
        if not 1 <= config.phy <= 7:
            return UNSUPPORTED
        if config.handle in manager.groups:
            return DISALLOWED
        item = manager.find_advertiser(config.advertising_handle)
        if (
            item is None
            or not item.periodic_interval
            or item.pawr is not None
            or self.associated_group(config.advertising_handle) is not None
        ):
            return UNKNOWN_ADV
        if config.framing == 2:
            return UNSUPPORTED
        if not (
            1 <= config.num_bis <= 31
            and 255 <= config.sdu_interval_us <= 0x0FFFFF
            and 1 <= config.max_sdu <= 4095
            and config.packing in (0, 1)
            and config.framing in (0, 1)
            and config.encryption in (0, 1)
            and len(config.broadcast_code) == 16
        ):
            return range_error
        if not manager.has_capacity(config.num_bis):
            return LIMITED
        if config.test is None and not (
            5 <= config.max_transport_latency_ms <= 4000 and 0 <= config.rtn <= 30
        ):
            return INVALID
        if config.test is not None:
            test = config.test
            if not (
                config.phy in (1, 2, 4)
                and 4 <= test.iso_interval <= 3200
                and 1 <= test.bn <= 7
                and 1 <= test.nse <= 31
                and test.nse % test.bn == 0
                and 1 <= test.irc <= 15
                and test.nse >= test.irc * test.bn
                and 0 <= test.pto <= 15
                and 1 <= test.max_pdu <= 251
            ):
                return UNSUPPORTED
        try:
            info = big_parameters(
                config,
                random=manager.random,
                channel_map=manager.current_channel_map(),
                used_access_addresses=manager.used_access_addresses(),
                seed_access_addresses=(
                    group.info.seed_access_address
                    for group in manager.groups.values()
                    if group.transmit and group.info is not None
                ),
            )
        except ValueError:
            return INVALID
        placeholder = info.encode()
        candidate = replace(item, big_info=placeholder)
        # Leave room for a later PA channel-map indication as well as BIGInfo.
        # Otherwise its extra ACAD can overlap every BIG anchor and starve PA.
        periodic_duration = max(
            periodic_time_us(candidate),
            periodic_time_us(
                replace(candidate, periodic_channel_update=(0, info.channel_map))
            ),
        )
        # An enabled train has a fixed interval. Before enable the Controller
        # may choose any interval up to the Host maximum (Vol 4, E, 7.8.103).
        periodic_interval = max(
            item.periodic_interval, required_periodic_interval(candidate)
        )
        if periodic_interval > item.periodic_interval_limit:
            return ErrorCode.PACKET_TOO_LONG_ERROR
        group = Big(
            config.handle,
            info,
            manager.allocate_handles(config.num_bis),
            tuple(range(1, config.num_bis + 1)),
            0,
            True,
            config.advertising_handle,
        )
        periodic_guard = LL_MAFS_US
        if (
            config.test is None
            and info.phy != Phy.LE_CODED
            and (
                info.duration_us
                + periodic_duration
                + BIG_PERIODIC_GUARD_US
                + LL_IFS_US
                + RADIO_SWITCH_TIME_US
                <= info.interval_us
            )
        ):
            periodic_guard = BIG_PERIODIC_GUARD_US
        start = max(
            manager.radio.now_us + 2000,
            item.periodic_next_us + periodic_duration + periodic_guard
            if item.periodic_enabled
            else 0,
        )
        anchor = first_radio_gap(
            manager.resource.reservations(),
            start,
            info.duration_us + LL_IFS_US + RADIO_SWITCH_TIME_US,
            start + info.interval_us,
        )
        if anchor is None:
            return LIMITED
        group.next_us = anchor + RADIO_SWITCH_TIME_US
        for handle in group.stream_handles:
            manager.iso.add(handle, True, isoal_parameters(info))
        manager.init_ciphers(group, config.broadcast_code)
        manager.groups[group.handle] = group
        manager.set_big_info(item, placeholder, periodic_interval)
        return SUCCESS

    def advertising_info(self, handle: int, start_us: int) -> bytes:
        group = self.associated_group(handle)
        if group is None or group.info is None:
            return b''
        steps = max(
            0,
            (start_us + 630 - group.next_us + group.info.interval_us - 1)
            // group.info.interval_us,
        )
        return replace(
            group.info,
            offset_us=group.next_us + steps * group.info.interval_us - start_us,
            payload_count=(group.counter + steps) * group.info.bn,
        ).encode()

    def terminate(self, handle: int, reason: int) -> int:
        from bscontroller.linklayer.broadcast import BigControl

        group = self._manager.groups.get(handle)
        if group is None:
            return UNKNOWN_ADV
        if not group.transmit:
            return DISALLOWED
        if reason not in set(ErrorCode):
            return INVALID
        if not group.reported:
            group.cancelled = True
            return SUCCESS
        if group.control is not None or group.pending_control is not None:
            return DISALLOWED
        start = group.counter + int(group.running)
        instant = start + 6
        group.pending_control = BigControl(
            bytes([1, reason]) + (instant & 0xFFFF).to_bytes(2, 'little'),
            instant,
            start=start,
            reason=reason,
        )
        return SUCCESS

    def update_channel_map(self, channel_map: int) -> None:
        from bscontroller.linklayer.broadcast import BigControl

        for group in self._manager.groups.values():
            info = group.info
            if (
                not group.transmit
                or info is None
                or info.channel_map == channel_map
                or group.control is not None
                or group.pending_control is not None
            ):
                continue
            start = group.counter + int(group.running)
            instant = start + 6
            group.pending_control = BigControl(
                b'\0'
                + channel_map.to_bytes(5, 'little')
                + (instant & 0xFFFF).to_bytes(2, 'little'),
                instant,
                start=start,
                channel_map=channel_map,
            )

    def transmit_payload(
        self, group: Big, associated: int, number: int, index: int
    ) -> IsoPdu | None:
        """Segment each associated burst once, including future pre-transmissions."""
        manager = self._manager
        info = group.info
        assert info is not None
        if associated not in group.payloads:
            first = max(group.payloads, default=group.counter - 1) + 1
            for event in range(first, associated + 1):
                anchor = group.next_us + (event - group.counter) * info.interval_us
                bursts = {}
                for bis_number, handle in zip(group.numbers, group.stream_handles):
                    stream = manager.iso.get_stream(handle, True)
                    bursts[bis_number] = stream.burst(anchor, event).pdus
                    if not manager.current(group):
                        return None
                group.payloads[event] = bursts
        return group.payloads[associated][number][index]

    def complete_event(self, group: Big) -> None:
        group.payloads.pop(group.counter, None)
        for handle in group.stream_handles:
            self._manager.iso.get_stream(handle, True).expire_payloads(group.counter)

    async def created(self, group: Big) -> None:
        manager = self._manager
        await wait_until_us(manager.radio, manager.radio.now_us + 1)
        if not manager.current(group):
            return
        snapshot = group.snapshot()
        if group.cancelled:
            manager.release(group)
            manager.listener.on_big_created(
                snapshot, ErrorCode.OPERATION_CANCELLED_BY_HOST_ERROR
            )
        else:
            group.reported = True
            manager.listener.on_big_created(snapshot, SUCCESS)

    def release(self, group: Big) -> None:
        if group.advertising_handle is not None:
            item = self._manager.find_advertiser(group.advertising_handle)
            if item is not None:
                self._manager.set_big_info(item, b'', None)
