# Copyright 2026 Xiaomi Corporation
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Small shared builders for BSWorld unit tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, TypeVar

from bsclock import AsyncioSimulationEventLoop

from bsworld.env import Env

T = TypeVar("T")


def make_env(tmp_path: Path) -> Env:
    """Build an isolated environment without probing the host machine."""
    bsim_dir = tmp_path / "build" / "babblesim" / "bsim"
    return Env(
        run_uid="uid",
        out_dir=tmp_path / "out",
        log_dir=tmp_path / "out" / "log",
        bsim_dir=bsim_dir,
    )


class FakeClock:
    """A simulation clock that grants every advance at once.

    It calls ``on_advance`` before each grant and records the targets.
    """

    def __init__(self, on_advance: Callable[[], None] = lambda: None) -> None:
        self.now_us = 0
        self.targets: list[int] = []
        self.on_advance = on_advance

    def advance_to_us(self, target_us: int) -> int:
        self.targets.append(target_us)
        self.on_advance()
        self.now_us = target_us
        return target_us


def run_on_test_clock(
    main: Callable[[], Coroutine[Any, Any, T]], clock: FakeClock | None = None
) -> T:
    """Run ``main()`` in an ``AsyncioSimulationEventLoop`` driven by ``clock``."""
    clock = clock or FakeClock()
    with asyncio.Runner(
        loop_factory=lambda: AsyncioSimulationEventLoop(clock)
    ) as runner:
        return runner.run(main())
