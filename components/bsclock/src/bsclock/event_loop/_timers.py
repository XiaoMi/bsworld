# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Deadlines and cancellation on an integer microsecond timeline."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import count
from typing import Generic, TypeVar

from pqdict import pqdict

T = TypeVar('T')


@dataclass(order=True, slots=True)
class _Timer(Generic[T]):
    deadline_us: int
    order: int
    item: T = field(compare=False)


class SimulationTimers(Generic[T]):
    """Keep pending work in deadline order, using sequence numbers for cancellation."""

    def __init__(self) -> None:
        self._pending: pqdict[int, _Timer[T]] = pqdict()
        self._order = count()

    def schedule(self, deadline_us: int, item: T) -> int:
        order = next(self._order)
        self._pending[order] = _Timer(deadline_us, order, item)
        return order

    def cancel(self, order: int) -> None:
        self._pending.pop(order, None)

    def next_deadline_us(self) -> int | None:
        timer = self._pending.topvalue(None)
        return timer.deadline_us if timer is not None else None

    def pop_due(self, now_us: int) -> Iterator[T]:
        while (
            timer := self._pending.topvalue(None)
        ) is not None and timer.deadline_us <= now_us:
            yield self._pending.popvalue().item

    def clear(self) -> None:
        self._pending.clear()
