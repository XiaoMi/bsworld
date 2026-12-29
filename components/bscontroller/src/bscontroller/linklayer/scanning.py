# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The scanning and initiating role: scan windows, slices and events."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from bscontroller.linklayer import LL_ADV_PRIMARY_CHANNELS
from bscontroller.linklayer.discovery import (
    Advertising,
    Initiating,
    ScanBackoff,
    Scanning,
    ScanWindow,
    scan_window_at,
)
from bscontroller.linklayer.results import ScanEvent
from bscontroller.linklayer.scanning_radio import receive_scan_event
from bscontroller.radio.base import Phy

if TYPE_CHECKING:
    from bscontroller.address import Address
    from bscontroller.linklayer.link import RadioLink
    from bscontroller.linklayer.protocols import ScanLifecyclePeer


class ScanningManager:
    def __init__(self, link: RadioLink, *, sync: ScanLifecyclePeer):
        self.link = link
        self._sync = sync
        self.active: Scanning | None = None
        self.initiating: Initiating | None = None
        self.cursor = 0

    def start(
        self, parameters: Scanning, address: Address, duration_us: int, period_us: int
    ) -> None:
        now = self.link.now_us
        self.active = replace(
            parameters,
            address=address,
            start_us=now,
            backoff=ScanBackoff(),
            duration_us=duration_us,
            period_us=period_us,
            deadline_us=now + duration_us if duration_us else None,
        )

    def stop(self) -> None:
        self.active = None
        self._sync.scan_disabled()

    def reset(self) -> None:
        self.active = None
        self.initiating = None
        self.cursor = 0

    def current(self, item: Scanning | Initiating) -> bool:
        """Whether ``item`` is still the Host's scan or initiation."""
        return item is self.active or item is self.initiating

    def start_initiating(self, item: Initiating) -> None:
        self.initiating = item

    def cancel_initiating(self) -> Initiating | None:
        item, self.initiating = self.initiating, None
        return item

    def pawr_initiating(self, item: Advertising, subevent: int) -> Initiating | None:
        """The pending initiation that connects in this subevent of ``item``."""
        initiating = self.initiating
        if (
            initiating is not None
            and initiating.pawr_advertising is item
            and initiating.pawr_subevent == subevent
        ):
            return initiating
        return None

    @property
    def primary_initiator(self) -> Initiating | None:
        item = self.initiating
        return item if item is not None and item.pawr_advertising is None else None

    def take_slice(self, end: int) -> ScanEvent | None:
        """Take the scan slice to run now, before ``end``; None without a role
        that scans the primary channels.

        Initiating and scanning each keep their own windows, and the duration
        and period rules of both apply first. The slice ends at the first
        boundary of either role, so neither role's window is covered by the
        other's slice. A role in its window gets the slice. When both are,
        they alternate: the turn advances once per slice handed out while
        both are in their windows. A slice can end early, after a received PDU
        or when new radio work needs the radio, so the share each role gets
        depends on how many slices the Link Layer takes, not on time alone.
        Between windows, the slice is idle.
        """
        while True:
            # Initiating through a PAwR train needs no primary channel scanning.
            scans = [
                item
                for item in (self.primary_initiator, self.active)
                if item is not None
            ]
            if not scans:
                return None
            events = [self.prepare_window(scan, end) for scan in scans]
            # A role whose duration or period ended has changed: plan again.
            if None not in events:
                break
        end = min(event.end_us for event in events)
        ready = [event for event in events if event.channel is not None]
        if not ready:
            return ScanEvent(end)
        event = ready[self.cursor % len(ready)]
        if len(ready) > 1:
            self.cursor += 1
        return replace(event, end_us=end)

    async def run_event(self, event: ScanEvent) -> None:
        with self.link.resource.claim(wake_times=self.link.wake_times):
            await receive_scan_event(self.link, event)

    def prepare_window(self, scan: Scanning | Initiating, end: int) -> ScanEvent | None:
        """Apply the duration and period rules, then the role's slice before
        ``end``: in its window, or idle until its next one.

        None if the rules ended the role or replaced it.
        """
        link = self.link
        now = link.now_us
        if (
            isinstance(scan, Scanning)
            and scan.deadline_us is not None
            and now >= scan.deadline_us
        ):
            if not scan.period_us:
                self.stop()
                link.listener.on_scan_timeout()
                return
            scan.start_us += scan.period_us
            scan.deadline_us = scan.start_us + scan.duration_us
            link.listener.on_scan_period()
            if not self.current(scan):
                return None
        if scan.start_us > now:
            return ScanEvent(min(end, scan.start_us))
        windows = scan.windows or (
            ScanWindow(
                Phy.LE_1M,
                scan.interval_us,
                scan.window_us,
                isinstance(scan, Scanning) and scan.active,
            ),
        )
        window, cycle, boundary = scan_window_at(windows, now - scan.start_us)
        end = min(end, scan.start_us + boundary)
        if isinstance(scan, Scanning):
            if window is not None:
                scan.active = window.active
            if scan.deadline_us is not None:
                end = min(end, scan.deadline_us)
        if window is not None:
            channel = LL_ADV_PRIMARY_CHANNELS[cycle % len(LL_ADV_PRIMARY_CHANNELS)]
            return ScanEvent(
                end,
                channel,
                window.phy,
                scan if scan is self.initiating else None,
            )
        return ScanEvent(end)
