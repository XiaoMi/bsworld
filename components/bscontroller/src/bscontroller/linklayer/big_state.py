# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared Broadcast Isochronous Group state models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bscontroller.linklayer.api import BigSnapshot, BigSyncConfig
from bscontroller.linklayer.bis import BigInfo, BisCipher
from bscontroller.linklayer.isoal import IsoPdu
from bscontroller.linklayer.scheduler import RadioPriority, RadioReservation
from bscontroller.linklayer.timing import window_widening
from bscontroller.radio.base import RADIO_SWITCH_TIME_US

if TYPE_CHECKING:
    from bscontroller.linklayer.discovery import PeriodicSync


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
