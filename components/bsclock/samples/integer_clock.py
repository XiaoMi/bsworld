# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Drive a synchronous simulation loop with integer microsecond deadlines."""

from bsclock import SimulationEventLoop


class Clock:
    def __init__(self) -> None:
        self.now_us = 0

    def advance_to_us(self, target_us: int) -> int:
        self.now_us = target_us
        return target_us


def main() -> None:
    loop = SimulationEventLoop(Clock())

    def record() -> None:
        print(f'Callback at {loop.now_us} us')

    loop.call_at_us(2_000, record)
    loop.call_at_us(3_000, record)
    while loop.next_deadline_us() is not None:
        loop.idle()
        loop.run_due()


if __name__ == '__main__':
    main()
