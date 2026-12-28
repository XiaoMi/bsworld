# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Type shell commands into a UML guest whose clock jumps to each time it asks for.

The commands reach the guest's shell through a Virtio console. `sleep 5` takes
5 seconds of simulation time, which pass at once: this script is the only
other participant, so it resumes the guest as soon as it asks to run, and
lets it go on at once when it reports its time.
"""

import argparse
import asyncio
import os
import signal
import subprocess
import tempfile
import time
from collections import deque
from collections.abc import Collection
from pathlib import Path

from bsuml.timetravel import UML_TIMEOUT, TimeTravelCalendar
from bsuml.vhost import VhostUserBackend

COMMANDS = ("date -u +%T", "sleep 5", "date -u +%T", "echo done")
PROMPT = b"# "
# How far the guest may run without reporting its own events.
FREE_RUN_NS = 1_000_000
# Virtio console: device ID and queues, from the Virtio specification.
CONSOLE_ID = 3
RECEIVE_QUEUE, TRANSMIT_QUEUE = 0, 1


class VirtioConsole:
    """A Virtio console on a vhost-user socket, as BSUML GuestDevices.

    Guest output arrives on the transmit queue and is printed by line. Input
    for the guest fills the buffers it posts on the receive queue.
    """

    def __init__(self, path: Path) -> None:
        self.backend = VhostUserBackend(path)
        self._input: deque[bytes] = deque()
        self._line = bytearray()
        self._at_prompt = False

    @property
    def prompt(self) -> bool:
        """The shell printed its prompt and waits for a command."""
        return self._at_prompt and not self._input

    def type(self, command: str) -> None:
        self._input.append(f"{command}\n".encode())
        self._at_prompt = False

    # GuestDevices: the guest may block on the vhost-user socket while it
    # runs, so the calendar services the same descriptors in every state.
    @property
    def transport_read_fds(self) -> Collection[int]:
        return self.backend.read_fds

    @property
    def read_fds(self) -> Collection[int]:
        return self.backend.read_fds

    @property
    def write_fds(self) -> Collection[int]:
        return self.backend.write_fds

    @property
    def notification_fds(self) -> Collection[int]:
        fd = self.backend.notification_fd
        return () if fd is None else (fd,)

    @property
    def has_input(self) -> bool:
        return bool(self._input)

    @property
    def has_notifications(self) -> bool:
        return self.backend.has_notifications

    @property
    def notifications_pending(self) -> bool:
        return self.backend.notifications_pending

    def flush_notifications(self) -> None:
        self.backend.flush_notifications()

    def service(self, readable: Collection[int], writable: Collection[int]) -> None:
        kicked = self.backend.service(readable, writable)
        if TRANSMIT_QUEUE in kicked:
            while (buffer := self.backend.pop(TRANSMIT_QUEUE)) is not None:
                self._print(buffer.read())
                # The guest's console driver waits for this with interrupts
                # off, so complete the buffer without an interrupt.
                self.backend.complete(TRANSMIT_QUEUE, buffer, 0, notify=False)

    def deliver_input(self) -> None:
        while self._input and (buffer := self.backend.pop(RECEIVE_QUEUE)) is not None:
            if buffer.capacity <= 0:
                raise ValueError("Virtio console has an empty input buffer")
            data = self._input[0]
            length = buffer.write(data[: buffer.capacity])
            if length < len(data):
                self._input[0] = data[length:]
            else:
                self._input.popleft()
            self.backend.complete(RECEIVE_QUEUE, buffer, length)

    def _print(self, data: bytes) -> None:
        data = data.replace(b"\r", b"")
        if not data:
            return
        self._line.extend(data)
        *lines, self._line[:] = self._line.split(b"\n")
        for line in lines:
            print(f"guest| {line.decode(errors='replace')}")
        self._at_prompt = self._line.endswith(PROMPT)


async def run(kernel: Path, rootfs: Path, work: Path) -> None:
    failures: list[Exception] = []
    calendar = TimeTravelCalendar(work / "calendar.sock", on_failure=failures.append)
    calendar.listen()
    console = VirtioConsole(work / "console.sock")
    console.backend.listen()
    # The guest boots from hostfs. UML still opens a disk for ubd0, root_fs
    # in the working directory by default, so give it an empty one.
    disk = work / "empty.img"
    disk.touch()
    command = [
        kernel,
        "mem=64M",
        "quiet",
        "root=/dev/root",
        "rootfstype=hostfs",
        f"rootflags={rootfs}",
        "ro",
        # setsid makes the shell's console its controlling terminal, so the
        # shell runs with job control. Arguments after "--" go to init.
        "init=/usr/bin/setsid",
        f"time-travel=ext:{calendar.path}",
        f"virtio_uml.device={console.backend.path}:{CONSOLE_ID}",
        "console=hvc0",
        "con=null",
        "umid=bsuml-sample",
        f"uml_dir={work}",
        f"ubd0={disk}",
        "--",
        "-c",
        "/bin/sh",
    ]
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    now_ns = 0
    started = time.monotonic()
    commands = deque(COMMANDS)
    try:
        calendar.connect(
            asyncio.get_running_loop(),
            now_ns=lambda: now_ns,
            alive=lambda: process.poll() is None,
            devices=console,
        )
        while commands or not console.prompt:
            if failures:
                raise failures[0]
            if console.prompt:
                console.type(commands.popleft())
            deadline = time.monotonic() + UML_TIMEOUT
            calendar.service_guest_output()
            calendar.deliver_guest_input(deadline)
            if calendar.request_ns is not None and calendar.request_ns <= now_ns:
                update_ns = calendar.resume(now_ns + FREE_RUN_NS, deadline)
                # The guest reports its time before it notifies the console:
                # time jumps there too, and the guest goes on.
                while update_ns is not None:
                    now_ns = max(now_ns, update_ns)
                    update_ns = calendar.proceed(now_ns + FREE_RUN_NS, deadline)
                continue
            due_ns = calendar.next_ns
            if due_ns is None:
                raise RuntimeError("the guest waits for nothing")
            # Nothing else runs, so time jumps straight to the guest's turn.
            now_ns = due_ns
    finally:
        # Stop the kernel before closing the calendar: UML panics when the
        # calendar closes while it runs.
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        calendar.close()
        console.backend.close()
    print(
        f"{now_ns / 1e9:.3f} s of simulation time "
        f"in {time.monotonic() - started:.3f} s of wall-clock time"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kernel", type=Path, help="UML kernel with time travel")
    parser.add_argument(
        "--rootfs",
        type=Path,
        default=Path("/"),
        help="root filesystem the guest mounts read-only (default: /)",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="bsuml-") as work:
        asyncio.run(run(args.kernel.resolve(), args.rootfs.resolve(), Path(work)))


if __name__ == "__main__":
    main()
