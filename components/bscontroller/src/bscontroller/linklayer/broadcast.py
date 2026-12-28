# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BIG group registry and dispatcher delegating to broadcaster and receiver roles.

See Bluetooth Core Vol 6, Part B, 4.4.6. Broadcaster (TX) logic lives in
``BigBroadcaster`` and synchronized receiver (RX) logic in ``BigReceiver``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import partial
from itertools import islice
from typing import TYPE_CHECKING

from bscontroller.errors import ErrorCode
from bscontroller.linklayer.api import BigConfig, BigSnapshot, BigSyncConfig
from bscontroller.linklayer.big_broadcaster import BigBroadcaster
from bscontroller.linklayer.big_receiver import BigReceiver
from bscontroller.linklayer.bis import (
    BIG_COUNTER_MASK,
    BigInfo,
    BisCipher,
    group_session_key,
)
from bscontroller.linklayer.iso import IsoDataPaths
from bscontroller.linklayer.iso_radio import run_big_event
from bscontroller.linklayer.isoal import IsoPdu
from bscontroller.linklayer.resource import PendingOperation
from bscontroller.linklayer.scheduler import RadioPriority, RadioReservation
from bscontroller.linklayer.timing import window_widening
from bscontroller.radio.base import RADIO_SWITCH_TIME_US, wait_until_us

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator
    from random import Random

    from bscontroller.config import ControllerConfig
    from bscontroller.linklayer.discovery import Advertising, PeriodicSync
    from bscontroller.linklayer.listener import BroadcastListener
    from bscontroller.linklayer.resource import RadioResourceManager
    from bscontroller.radio.base import Radio


@dataclass
class BigControl:
    payload: bytes
    instant: int
    start: int = 0
    channel_map: int | None = None
    reason: int | None = None


@dataclass
class BisRxQuality:
    crc_errors: int = 0
    unreceived: int = 0


@dataclass
class Big:
    handle: int
    info: BigInfo | None
    stream_handles: tuple[int, ...]
    numbers: tuple[int, ...]
    next_us: int
    transmit: bool
    advertising_handle: int | None = None
    sync_config: BigSyncConfig | None = None
    sync: PeriodicSync | None = None
    last_acquisition_event: int | None = None
    counter: int = 0
    reported: bool = False
    cancelled: bool = False
    deadline_us: int | None = None
    last_rx_us: int = 0
    widening_us: int = 30
    sca: int = 0
    cssn: int = 0
    control: BigControl | None = None
    pending_control: BigControl | None = None
    running: bool = False
    received_cssn: int | None = None
    ciphers: dict[int, BisCipher] = field(default_factory=dict)
    rx_quality: dict[int, BisRxQuality] = field(default_factory=dict)
    # Cache by associated BIG event, not RF transmission time: pre-transmission
    # and repetition must use identical plaintext and CCM nonce.
    payloads: dict[int, dict[int, tuple[IsoPdu, ...]]] = field(default_factory=dict)

    def reservation(self, local_sca: int) -> RadioReservation:
        assert self.info is not None
        start = self.next_us - RADIO_SWITCH_TIME_US
        end = self.next_us + self.info.duration_us
        if not self.transmit:
            start -= self.receive_window_us(self.next_us, local_sca)
            end += self.receive_window_us(end, local_sca)
        return RadioReservation(
            start, end - start, self.info.interval_us, RadioPriority.ISOCHRONOUS
        )

    def snapshot(self) -> BigSnapshot:
        return BigSnapshot(self.handle, self.info, self.stream_handles)

    def associated_event(self, subevent: int) -> int:
        assert self.info is not None
        group = subevent // self.info.bn
        return self.counter + max(0, group - self.info.irc + 1) * self.info.pto

    def receive_window_us(
        self, target_us: int, local_sca: int, *, active: bool = False
    ) -> int:
        return self.widening_us + window_widening(
            target_us - self.last_rx_us, self.sca, local_sca=local_sca, active=active
        )


class BroadcastManager:
    def __init__(
        self,
        radio: Radio,
        listener: BroadcastListener,
        iso: IsoDataPaths,
        *,
        resource: RadioResourceManager,
        config: ControllerConfig,
        random: Random,
        sleep_clock_accuracy: Callable[[], int],
        transmit: Callable[..., Awaitable[int | None]],
        used_access_addresses: Callable[[], set[int]],
        available_handles: Callable[[], Iterator[int]],
        free_handle_count: Callable[[], int],
        find_advertiser: Callable[[int], Advertising | None],
        set_big_info: Callable[[Advertising, bytes, int | None], None],
        find_sync: Callable[[int], PeriodicSync | None],
        channel_map: Callable[[], int],
    ):
        self.radio = radio
        self.listener = listener
        self.groups: dict[int, Big] = {}
        self.iso = iso
        self.resource = resource
        self.transmit = transmit
        self.random = random
        self._config = config
        self._sleep_clock_accuracy = sleep_clock_accuracy
        self.used_access_addresses = used_access_addresses
        self._available_handles = available_handles
        self._free_handle_count = free_handle_count
        self.find_advertiser = find_advertiser
        self.set_big_info = set_big_info
        self.find_sync = find_sync
        self.current_channel_map = channel_map
        self.broadcaster = BigBroadcaster(self)
        self.receiver = BigReceiver(self)

    @property
    def sleep_clock_accuracy(self) -> int:
        return self._sleep_clock_accuracy()

    def reset(self) -> None:
        self.groups.clear()

    def has_capacity(self, count: int) -> bool:
        return (
            len(self.groups) < self._config.max_bigs
            and len(self.connection_handles()) + count <= self._config.max_bis
            and count <= self._free_handle_count()
        )

    def connection_handles(self) -> frozenset[int]:
        """Include pending acquisitions, whose handles are not yet ISO streams."""
        return frozenset(
            handle for group in self.groups.values() for handle in group.stream_handles
        )

    def allocate_handles(self, count: int) -> tuple[int, ...]:
        return tuple(islice(self._available_handles(), count))

    @staticmethod
    def init_ciphers(group: Big, code: bytes) -> None:
        info = group.info
        assert info is not None
        if info.encrypted:
            key = group_session_key(code, info.gskd)
            group.ciphers = {
                number: BisCipher(key, info.giv, info.access_address(number))
                for number in (0, *group.numbers)
            }

    def current(self, group: Big) -> bool:
        """Whether ``group`` is still the BIG the Host knows by its handle."""
        return self.groups.get(group.handle) is group

    # -- Broadcaster (TX) delegation ----------------------------------------

    def associated_group(self, advertising_handle: int) -> Big | None:
        return self.broadcaster.associated_group(advertising_handle)

    def create(self, config: BigConfig) -> int:
        return self.broadcaster.create(config)

    def advertising_info(self, handle: int, start_us: int) -> bytes:
        return self.broadcaster.advertising_info(handle, start_us)

    def terminate(self, handle: int, reason: int) -> int:
        return self.broadcaster.terminate(handle, reason)

    def update_channel_map(self, channel_map: int) -> None:
        self.broadcaster.update_channel_map(channel_map)

    def transmit_payload(
        self, group: Big, associated: int, number: int, index: int
    ) -> IsoPdu | None:
        return self.broadcaster.transmit_payload(group, associated, number, index)

    # -- Synchronized Receiver (RX) delegation ------------------------------

    def iso_link_quality(self, handle: int) -> tuple[int, tuple[int, ...]]:
        return self.receiver.iso_link_quality(handle)

    def synchronize(self, config: BigSyncConfig) -> int:
        return self.receiver.synchronize(config)

    def observed_info(
        self, sync: PeriodicSync, acad: bytes, packet_start_us: int
    ) -> None:
        self.receiver.observed_info(sync, acad, packet_start_us)

    def terminate_sync(self, handle: int) -> int:
        return self.receiver.terminate_sync(handle)

    def listening(self, group: Big) -> None:
        self.receiver.listening(group)

    def received(self, group: Big, start_us: int, offset_us: int) -> None:
        self.receiver.received(group, start_us, offset_us)

    def mic_failure(self, group: Big) -> None:
        self.receiver.mic_failure(group)

    def crc_error(self, group: Big, number: int) -> None:
        self.receiver.crc_error(group, number)

    def control_received(self, group: Big, payload: bytes, cssn: int) -> None:
        self.receiver.control_received(group, payload, cssn)

    def expire(self) -> None:
        self.receiver.expire()

    # -- Shared event lifecycle & scheduling --------------------------------

    def completed(self, group: Big, received: dict[int, list[IsoPdu | None]]) -> None:
        """Advance one live BIG event, delivering each selected BIS once."""
        info = group.info
        assert info is not None
        if not self.current(group):
            return
        if group.transmit:
            self.broadcaster.complete_event(group)
        elif not self.receiver.complete_event(group, received):
            return
        group.counter += 1
        group.next_us += info.interval_us

    def release(self, group: Big) -> None:
        self.groups.pop(group.handle, None)
        self.receiver.release(group)
        for handle in group.stream_handles:
            if self.iso.contains(handle):
                self.iso.release(handle)
        self.broadcaster.release(group)

    def close(self, group: Big, reason: int) -> None:
        snapshot = group.snapshot()
        self.release(group)
        if group.transmit:
            self.listener.on_big_terminated(
                group.handle, ErrorCode.CONNECTION_TERMINATED_BY_LOCAL_HOST_ERROR
            )
        elif group.reported:
            self.listener.on_big_lost(group.handle, reason)
        else:
            self.listener.on_big_synchronized(snapshot, reason)

    def update(self) -> None:
        """End groups that timed out, lost their periodic sync or would wrap
        their counter, and apply the latest Host channel map.
        """
        self.expire()
        # A second classification may arrive while the first control procedure
        # is pending. Apply the latest Host map once that procedure completes.
        self.update_channel_map(self.current_channel_map())
        for group in tuple(self.groups.values()):
            info, sync, control = group.info, group.sync, group.control
            if info is None:
                if sync is not None and self.find_sync(sync.handle) is not sync:
                    self.close(
                        group, ErrorCode.CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR
                    )
            elif (
                control is None or group.counter < control.instant
            ) and group.associated_event(
                info.nse - 1
            ) * info.bn + info.bn > BIG_COUNTER_MASK:
                self.close(group, ErrorCode.CONNECTION_TERMINATED_BY_LOCAL_HOST_ERROR)

    def prepare(self) -> list[PendingOperation]:
        operations = []
        for group in self.groups.values():
            if not self.current(group):
                continue
            if group.transmit and not group.reported:
                operations.append(
                    PendingOperation(
                        self.radio.now_us + 1,
                        RadioPriority.EXPIRY,
                        group,
                        partial(self.broadcaster.created, group),
                    )
                )
            elif (
                group.info is None
                and group.sync is not None
                and group.sync.big_info is not None
            ):
                operations.append(
                    PendingOperation(
                        self.radio.now_us + 1,
                        RadioPriority.EXPIRY,
                        group,
                        partial(self.receiver.acquire, group),
                    )
                )
            if group.deadline_us is not None:
                operations.append(
                    PendingOperation(
                        group.deadline_us,
                        RadioPriority.EXPIRY,
                        group,
                        partial(self._expired, group),
                    )
                )
            info = group.info
            if info is None:
                continue
            if group.control is not None and group.counter >= group.control.instant:
                operations.append(
                    PendingOperation(
                        group.next_us
                        if group.control.reason is not None
                        else group.next_us - RADIO_SWITCH_TIME_US,
                        RadioPriority.EXPIRY,
                        group,
                        partial(self._instant, group),
                    )
                )
                continue
            operations.append(
                PendingOperation(
                    group.reservation(self.sleep_clock_accuracy).start_us,
                    RadioPriority.ISOCHRONOUS,
                    group,
                    partial(self._run, group),
                )
            )
        return operations

    async def _expired(self, group: Big) -> None:
        assert group.deadline_us is not None
        await wait_until_us(self.radio, group.deadline_us)

    async def _instant(self, group: Big) -> None:
        control, info = group.control, group.info
        assert control is not None and info is not None
        await wait_until_us(
            self.radio,
            group.next_us
            if control.reason is not None
            else group.next_us - RADIO_SWITCH_TIME_US,
        )
        if not self.current(group):
            return
        if control.reason is not None:
            self.close(group, control.reason)
        else:
            assert control.channel_map is not None
            group.info = replace(info, channel_map=control.channel_map)
            group.control = None

    async def _run(self, group: Big) -> None:
        if (
            group.pending_control is not None
            and group.counter >= group.pending_control.start
        ):
            group.control = group.pending_control
            group.pending_control = None
            group.cssn = (group.cssn + 1) & 7
        group.running = True
        try:
            await run_big_event(self, group)
        finally:
            group.running = False

    def reservations(self, exclude: object = None) -> list[RadioReservation]:
        return [
            group.reservation(self.sleep_clock_accuracy)
            for group in self.groups.values()
            if group is not exclude and group.info is not None
        ]
