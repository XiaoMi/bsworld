# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Connectionless LE contexts, scan windows/backoff and periodic channel maps.

Role managers own the live records and execute their radio work.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from bscontroller.address import Address, OwnAddressType
from bscontroller.linklayer import (
    LL_ADV_PRIMARY_CHANNEL_MAP_ALL,
    LL_CHANNEL_MAP_SIZE,
    LL_DATA_CHANNEL_MAP_ALL,
    LL_SCAN_BACKOFF_COUNT_MAX,
    LL_SCAN_BACKOFF_COUNT_MIN,
    LL_SCAN_BACKOFF_OUTCOME_COUNT,
    LL_SCAN_BACKOFF_SCALE,
    LL_SYNC_CTE_TYPE_ABSENT,
    PDU_ADV_CTE_TYPE_SHIFT,
    PDU_CONTROL_INSTANT_SIZE,
    AdvertisingMode,
    AdvertisingPduType,
)
from bscontroller.linklayer.advertising_pdu import AdvertisingCoding, SyncInfo
from bscontroller.linklayer.parameters import Parameters, valid_channel_map
from bscontroller.linklayer.pawr import (
    PawrAdvertiser,
    PawrSync,
    PawrTiming,
    acad_structures,
)
from bscontroller.linklayer.timing import (
    LL_DEFAULT_ADV_INTERVAL_US,
    LL_INSTANT_PAST_THRESHOLD,
    counter_distance,
    window_widening,
)
from bscontroller.radio.base import Phy

if TYPE_CHECKING:
    from bscontroller.linklayer.bis import BigInfo


# Bluetooth Assigned Numbers, Common Data Types: Channel Map Update Indication,
# carried in periodic advertising ACAD (Core Vol 6, Part B, 2.3.4.8).
AD_TYPE_CHANNEL_MAP_UPDATE_INDICATION = 0x28


@dataclass
class Advertising:
    address: Address
    handle: int = field(kw_only=True)
    random_address: Address | None = None
    interval_us: int = LL_DEFAULT_ADV_INTERVAL_US
    interval_max_us: int = LL_DEFAULT_ADV_INTERVAL_US
    channel_map: int = LL_ADV_PRIMARY_CHANNEL_MAP_ALL
    pdu_type: int = AdvertisingPduType.ADV_NONCONN_IND
    data: bytearray = field(default_factory=bytearray)
    scan_response: bytearray = field(default_factory=bytearray)
    enabled: bool = False
    enable_count: int = field(default=0, init=False)
    next_us: int = 0
    extended: bool = False
    sid: int = 0
    did: int = 0
    periodic_interval: int = 0
    periodic_interval_max: int = 0
    periodic_data: bytearray = field(default_factory=bytearray)
    # Encoded BIGInfo ACAD, refreshed at each AUX_SYNC_IND's actual anchor.
    big_info: bytes = b''
    periodic_enabled: bool = False
    periodic_next_us: int = 0
    periodic_counter: int = 0
    # Assigned when periodic advertising is enabled, not while configuring a set.
    periodic_aa: int = 0
    periodic_crc: int = 0
    # Periodic data has its own Advertising DID (Core Vol 6, Part B, 4.4.2.11).
    # AUX_SYNC_IND carries it in an ADI field only while the Host enabled one.
    periodic_did: int = 0
    periodic_adi: bool = False
    # paEventCounter of the last AUX_SYNC_IND actually transmitted, if any.
    # A sync transfer names it as lastPaEventCounter (Core Vol 6, Part B, 2.4.2.27).
    periodic_last_counter: int | None = None
    # The train's data channels, and a pending Channel Map Update Indication:
    # (Instant, ChM) (Core Vol 6, Part B, 2.3.4.8 and 4.4.2.12).
    periodic_channel_map: int = LL_DATA_CHANNEL_MAP_ALL
    periodic_channel_update: tuple[int, int] | None = None
    # PAwR configuration, and its live state while the train is enabled.
    pawr: PawrTiming | None = None
    pawr_response_slots: int = 0
    pawr_state: PawrAdvertiser | None = None
    events: int = 0
    target: Address | None = None
    high_duty: bool = False
    deadline_us: int | None = None
    max_events: int = 0
    primary_phy: Phy = Phy.LE_1M
    secondary_phy: Phy = Phy.LE_1M
    primary_coding: AdvertisingCoding = AdvertisingCoding.NO_PREFERENCE
    secondary_coding: AdvertisingCoding = AdvertisingCoding.NO_PREFERENCE
    mode: int = AdvertisingMode.NONCONNECTABLE_NONSCANNABLE
    notify_scan_request: bool = False
    filter_policy: int = 0
    anonymous: bool = False
    tx_power_dbm: int = 0
    include_tx_power: bool = False
    own_address_type: int = OwnAddressType.PUBLIC
    identity_address: Address | None = None
    local_rpa: Address | None = None
    identity_target: Address | None = None
    privacy_peer: Address | None = None
    decision: bool = False
    decision_address: bool = False
    decision_adi: bool = False
    decision_flags: int = 0
    decision_data: bytes = b''
    _event_airtime: tuple[tuple, int] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _periodic_airtime: tuple[tuple, int] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        # Live advertising payloads use mutable buffers.
        if not isinstance(self.data, bytearray):
            self.data = bytearray(self.data)
        if not isinstance(self.scan_response, bytearray):
            self.scan_response = bytearray(self.scan_response)
        if not isinstance(self.periodic_data, bytearray):
            self.periodic_data = bytearray(self.periodic_data)

    @property
    def periodic_interval_limit(self) -> int:
        """A running train has a fixed interval; a disabled one may grow."""
        return (
            self.periodic_interval
            if self.periodic_enabled
            else self.periodic_interval_max or self.periodic_interval
        )


@dataclass
class ScanWindow:
    phy: Phy
    interval_us: int
    window_us: int
    active: bool = False


def scan_window_at(
    windows: tuple[ScanWindow, ...], elapsed_us: int
) -> tuple[ScanWindow | None, int, int]:
    """Phase PHY windows while preserving each PHY's own interval and channel cycle."""
    phase = 0
    active = []
    boundaries = []
    round_us = sum(window.window_us for window in windows)
    for index, window in enumerate(windows):
        if elapsed_us < phase:
            boundaries.append(phase)
        else:
            # Overcommitted scan windows share a round, without starving a PHY.
            interval = max(window.interval_us, round_us)
            cycle, offset = divmod(elapsed_us - phase, interval)
            start = phase + cycle * interval
            if offset < window.window_us:
                active.append((start, -index, window, cycle))
                boundaries.append(start + window.window_us)
            else:
                boundaries.append(start + interval)
        phase += window.window_us
    if active:
        _, _, window, cycle = max(active, key=lambda entry: entry[:2])
        return window, cycle, min(boundaries)
    return None, 0, min(boundaries)


@dataclass
class ScanBackoff:
    count: int = LL_SCAN_BACKOFF_COUNT_MIN
    upper_limit: int = LL_SCAN_BACKOFF_COUNT_MIN
    successes: int = 0
    failures: int = 0

    def permit(self) -> bool:
        """Decrement backoffCount; a SCAN_REQ may be sent only when it reaches zero
        (Core Vol 6, Part B, 4.4.3.2).
        """
        self.count = max(0, self.count - 1)
        return self.count == 0

    def complete(self, success: bool, generator: random.Random) -> None:
        """Core Vol 6, Part B, 4.4.3.2: two consecutive outcomes halve or double
        upperLimit.
        """
        self.successes = self.successes + 1 if success else 0
        self.failures = self.failures + 1 if not success else 0
        if self.successes == LL_SCAN_BACKOFF_OUTCOME_COUNT:
            self.upper_limit = max(
                LL_SCAN_BACKOFF_COUNT_MIN, self.upper_limit // LL_SCAN_BACKOFF_SCALE
            )
            self.successes = 0
        elif self.failures == LL_SCAN_BACKOFF_OUTCOME_COUNT:
            self.upper_limit = min(
                LL_SCAN_BACKOFF_COUNT_MAX, self.upper_limit * LL_SCAN_BACKOFF_SCALE
            )
            self.failures = 0
        self.count = generator.randint(LL_SCAN_BACKOFF_COUNT_MIN, self.upper_limit)


@dataclass
class Scanning:
    address: Address
    interval_us: int
    window_us: int
    active: bool = False
    start_us: int = 0
    windows: tuple[ScanWindow, ...] = ()
    duration_us: int = 0
    period_us: int = 0
    deadline_us: int | None = None
    filter_policy: int = 0
    backoff: ScanBackoff = field(default_factory=ScanBackoff)
    own_address_type: int = OwnAddressType.PUBLIC
    identity_address: Address | None = None
    extended: bool = False


@dataclass
class Initiating:
    address: Address
    peer: Address
    interval_us: int
    window_us: int
    parameters: Parameters
    start_us: int
    windows: tuple[ScanWindow, ...] = ()
    phy_parameters: dict[Phy, Parameters] | None = None
    filter_policy: int = 0
    own_address_type: int = OwnAddressType.PUBLIC
    identity_address: Address | None = None
    local_rpa: Address | None = None
    backoff: ScanBackoff = field(default_factory=ScanBackoff)
    # Connect through a local PAwR train's subevent instead of scanning (Core
    # Vol 6, Part B, 4.4.2.12.2; Vol 4, Part E, 7.8.66).
    pawr_advertising: Advertising | None = None
    pawr_subevent: int = 0
    # A sent AUX_CONNECT_REQ awaits its AUX_CONNECT_RSP: the initiation is
    # committed and the Host cannot cancel it.
    committed: bool = False

    @contextmanager
    def committing(self) -> Iterator[None]:
        """Commit the initiation while a sent AUX_CONNECT_REQ awaits its
        response. This is a commit, not the initiation's lifetime, which
        ``ScanningManager.current`` checks.
        """
        self.committed = True
        try:
            yield
        finally:
            self.committed = False


@dataclass(frozen=True)
class TransferOrigin:
    """The connection and peer Service_Data that delivered a sync (Core Vol 6, Part
    B, 5.1.13; Vol 4, Part E, 7.7.65.24).
    """

    connection_handle: int
    service_data: int


@dataclass
class PeriodicSync:
    address: Address
    sid: int
    timeout_us: int
    deadline_us: int | None = None
    skip: int = 0
    reports_enabled: bool = True
    info: SyncInfo | None = None
    next_us: int = 0
    counter: int = 0
    last_rx_us: int = 0
    established: bool = False
    phy: Phy = Phy.LE_1M
    use_list: bool = False
    handle: int = 0
    channel_map_update: tuple[int, int] | None = None
    # Duplicate filtering compares the ADI of the previous report that carried
    # one, or None if that report was truncated (Core Vol 6, Part B, 4.4.5.1.1).
    filter_duplicates: bool = False
    reported_adi: int | None = None
    # paEventCounter of the AUX_SYNC_IND received at last_rx_us.
    last_counter: int = 0
    # The AdvA that described this train on air: an RPA stays unresolved here,
    # unlike ``address`` (Core Vol 6, Part B, 2.4.2.27).
    advertiser_address: Address | None = None
    # Set while synchronizing from LL_PERIODIC_SYNC_IND, and kept for its event.
    transfer: TransferOrigin | None = None
    # Sender clock drift since syncConnEventCount, widening only the first
    # receive windows (Core Vol 6, Part B, 5.1.13.1).
    transfer_widening_us: int = 0
    # CTE_Type: CTEs, or their absence, that fail synchronization at the first
    # AUX_SYNC_IND; ignored once synchronized (Core Vol 6, Part B, 4.4.3.4).
    cte_type: int = 0
    # Set for a PAwR train (Core Vol 6, Part B, 4.4.5.1.2).
    pawr: PawrSync | None = None
    # BIGInfo and the start of its AUX_SYNC_IND belong to this PA acquisition.
    big_info: tuple[BigInfo, int] | None = None

    def receive_window_widening(self, target_us: int, *, local_sca: int) -> int:
        """Include both sleep clocks and the initial transfer allowance (6.B.4.2.4)."""
        assert self.info is not None
        return (
            window_widening(
                target_us - self.last_rx_us, self.info.sca, local_sca=local_sca
            )
            + self.transfer_widening_us
        )

    def excludes(self, cte_info: int | None) -> bool:
        """CTE_Type excludes a packet with this CTEInfo, or without one."""
        kind = (
            LL_SYNC_CTE_TYPE_ABSENT
            if cte_info is None
            else 1 << (cte_info >> PDU_ADV_CTE_TYPE_SHIFT)
        )
        return bool(self.cte_type & kind)

    def receive_channel_map(self, acad: bytes) -> None:
        """Keep the last valid future ChM/Instant update; malformed AD structures end
        parsing.
        """
        try:
            structures = acad_structures(acad)
        except ValueError:
            return
        for ad_type, value in structures:
            if (
                ad_type != AD_TYPE_CHANNEL_MAP_UPDATE_INDICATION
                or len(value) != LL_CHANNEL_MAP_SIZE + PDU_CONTROL_INSTANT_SIZE
            ):
                continue
            channels = int.from_bytes(value[:LL_CHANNEL_MAP_SIZE], 'little')
            instant = int.from_bytes(value[LL_CHANNEL_MAP_SIZE:], 'little')
            if not valid_channel_map(channels):
                continue
            if counter_distance(instant, self.counter) >= LL_INSTANT_PAST_THRESHOLD:
                continue
            self.channel_map_update = (instant, channels)

    def apply_channel_map(self) -> None:
        """Switch to the ACAD channel map once the event counter reaches its Instant
        (Core Vol 6, Part B, 2.3.4.8).
        """
        if self.channel_map_update is None:
            return
        instant, channels = self.channel_map_update
        if counter_distance(self.counter, instant) < LL_INSTANT_PAST_THRESHOLD:
            assert self.info is not None
            self.info = replace(self.info, channel_map=channels)
            self.channel_map_update = None

    @property
    def event_step(self) -> int:
        return self.skip + 1 if self.established else 1
