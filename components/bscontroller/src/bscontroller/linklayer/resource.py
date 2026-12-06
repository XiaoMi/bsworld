# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared-radio arbitration over role-published reservations.

Role owners compute protocol-specific windows and handle missed events. The
arbiter only orders operations, grants deadlines, and checks overlapping windows.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass

from bscontroller.linklayer.scheduler import (
    RadioPriority,
    RadioReservation,
    higher_priority_overlap,
)


@dataclass(frozen=True)
class PendingOperation:
    """One due radio activity; run() performs it on the owning link."""

    due_us: int
    priority: RadioPriority
    owner: object
    run: Callable[[], Awaitable[object]]
    # Equal-time connections rotate by their last served event.
    order: int = 0
    protected: Callable[[], RadioReservation] | None = None


class RadioGrant:
    """The radio time one claimed event may use; no deadline means no limit.

    A scan event's grant also has ``wake_times``, the times the planner must
    run again: work planned during the event then ends its searches.
    ``interrupt_at_us`` returns the earliest new wake time and lowers
    ``deadline_us`` to it. The searches for a primary PDU and for the
    auxiliary PDUs it points to poll it. A response expected T_IFS after a
    request does not, so new work cannot cut it short; the response is still
    bounded by ``deadline_us``, which an earlier poll may have lowered.
    """

    def __init__(
        self,
        deadline_us: int | None = None,
        wake_times: Callable[[], set[int]] | None = None,
    ):
        self.deadline_us = deadline_us
        self.interrupt_at_us: Callable[[], int | None] | None = None
        if wake_times is not None:
            self._wake_times = wake_times
            self._scheduled = wake_times()
            self.interrupt_at_us = self._interrupt_at_us

    def fits(self, end_us: int) -> bool:
        return self.deadline_us is None or end_us <= self.deadline_us

    def _interrupt_at_us(self) -> int | None:
        # This deadline also covers a frame acquired just before the end of
        # address search. A frame that completes sooner is unaffected.
        deadline = min(self._wake_times() - self._scheduled, default=None)
        if deadline is not None and (
            self.deadline_us is None or deadline < self.deadline_us
        ):
            self.deadline_us = deadline
        return self.deadline_us


class RadioResourceManager:
    def __init__(
        self,
        now_us: Callable[[], int],
        reservations: Callable[[object], list[RadioReservation]],
    ):
        self._now_us = now_us
        self._reservations = reservations
        # The current event's grant; outside events the radio is unlimited.
        self.grant = RadioGrant()

    @staticmethod
    def select(operations: list[PendingOperation]) -> PendingOperation:
        """Earliest due event, then radio priority and per-role fairness."""
        return min(
            operations, key=lambda entry: (entry.due_us, entry.priority, entry.order)
        )

    @contextmanager
    def claim(
        self,
        owner: object = None,
        *,
        protected: RadioReservation | None = None,
        wake_times: Callable[[], set[int]] | None = None,
    ):
        """Grant an event the radio until the next competing reservation, and
        restore the previous grant on all exits.

        With ``wake_times``, work planned during the event interrupts it; see
        ``RadioGrant``.
        """
        grant = RadioGrant(self.radio_limit(owner, protected=protected), wake_times)
        previous, self.grant = self.grant, grant
        try:
            yield grant
        finally:
            self.grant = previous

    async def execute(self, operation: PendingOperation) -> None:
        protected = operation.protected() if operation.protected is not None else None
        with self.claim(operation.owner, protected=protected):
            await operation.run()

    def reservations(self, *, exclude: object = None) -> list[RadioReservation]:
        """Role owners publish windows; the arbiter does not traverse their state."""
        return self._reservations(exclude)

    def admit(
        self,
        owner: object,
        start_us: int,
        end_us: int,
        priority: RadioPriority,
        *,
        earliest_us: int | None = None,
    ) -> bool:
        """Admit an anchored event only when it can start and retain its priority.

        Role managers decide how to advance a missed event. The radio arbiter owns
        overlap policy rather than duplicating it in transmit/receive executors.
        """
        return (
            earliest_us is None or start_us >= earliest_us
        ) and not higher_priority_overlap(
            self.reservations(exclude=owner), start_us, end_us, priority
        )

    def radio_limit(
        self, owner: object = None, *, protected: RadioReservation | None = None
    ) -> int | None:
        now = self._now_us() + 1
        protected_window = (
            protected.window_after(now) if protected is not None else None
        )
        starts = []
        for reservation in self.reservations(exclude=owner):
            window = reservation.window_after(now)
            if window is None:
                continue
            if (
                protected is not None
                and protected_window is not None
                and reservation.priority > protected.priority
                and protected_window[0] < window[1]
                and window[0] < protected_window[1]
            ):
                # A lower-priority exchange cannot run in the reserved first
                # exchange; only its later appearances bound work.
                last = protected_window[1]
                window = reservation.window_after(max(window[1], last))
                if window is not None and window[0] < last:
                    window = reservation.window_after(window[1])
            if window is not None and window[0] > now:
                starts.append(window[0])
        return min(starts) if starts else None
