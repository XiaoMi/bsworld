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
#
"""User Mode Linux guests on their Controller's thread and clock."""

from __future__ import annotations

import asyncio
import os
import zlib
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from bsuml.timetravel import TimeTravelCalendar

from bsworld.runtime.pipe import LogCapture

from .scheduler import SchedulerLoop, TimeTravelScheduler
from .virtio import GuestVirtio

if TYPE_CHECKING:
    from datetime import datetime

    from bscontroller import HostPort

    from bsworld.devices import BSController
    from bsworld.remote import Channel, RemoteTask
    from bsworld.runtime.proc import Proc, ProcessManager
    from bsworld.topology import BluetoothTopology


class UmlGuest:
    """A UML kernel with Virtio Bluetooth and a Virtio console.

    The guest is the Host of ``controller`` and runs in that Controller's
    thread, on its clock; it does not join the PHY itself. Open it inside
    ``topo.run(main)`` with ``async with``, so it stops before ``main()``
    returns. It starts at the simulated instant it is opened. Starting and
    stopping block the Controller's loop on purpose: simulation time stands
    still meanwhile.

    The supplied rootfs is mounted read-only through hostfs. The init path is
    absolute within that root. Send commands through ``shell`` and match
    output with ``wait_log()``. Each call is a message to the Controller's
    thread, so it takes effect when that thread next runs.

    The test kernel uses UML_RANDOM_SEED derived from the guest label. It also
    mixes its command line into the random pool, so the guest uses stable
    relative socket and instance paths.
    """

    def __init__(
        self,
        topo: BluetoothTopology,
        controller: BSController,
        *,
        kernel: Path,
        init: str | Path,
        label: str,
        rootfs: Path = Path("/"),
        log_subdir: Path | str | None = None,
    ) -> None:
        self.controller = controller
        self.label = label
        self._topo = topo
        self._lifetime: RemoteTask[None] | None = None
        self._runtime = GuestRuntime(
            controller,
            state_dir=topo.socket_dir,
            log_dir=topo.test_log_dir,
            processes=topo.pm,
            kernel=kernel,
            init=init,
            label=label,
            wall_clock_start=topo.env.wall_clock_start,
            rootfs=rootfs,
            log_subdir=log_subdir,
        )
        self.shell = GuestShell(self._runtime)

    async def __aenter__(self) -> UmlGuest:
        await self.start()
        return self

    async def __aexit__(self, _exc_type, error: BaseException | None, _tb) -> None:
        await self._stop(error)

    async def start(self) -> None:
        """Boot the guest and run it until it first waits for simulated time."""
        self._topo._attach_uml_guest(self)
        try:
            self._lifetime = self.controller.submit(self._runtime.serve)
            await self._lifetime.receive()
        except BaseException as error:
            # A cancelled start may have booted the guest already.
            await self._stop(error)
            raise

    async def stop(self) -> None:
        """Stop the guest and raise any failure that has not been reported."""
        await self._stop()

    async def _stop(self, error: BaseException | None = None) -> None:
        lifetime = self._lifetime
        try:
            if lifetime is not None:
                if not lifetime.done():
                    try:
                        lifetime.send(error)
                    except RuntimeError:
                        # Controller shutdown closes the guest on its own loop.
                        pass
                await asyncio.shield(lifetime)
        except Exception as cleanup_error:
            if error is None:
                raise
            if cleanup_error is not error:
                error.add_note(
                    f"{self.label}: guest shutdown failed: {cleanup_error!r}"
                )
        finally:
            self._topo._detach_uml_guest(self)

    async def wait_log(self, pattern: str, *, timeout: float = 30.0) -> str:
        """Wait for the next console line matching ``pattern``; see ``LogCapture``.

        ``timeout`` counts simulation seconds on the guest's clock. If the
        guest fails first, raise that failure.
        """
        return await self.controller.call(
            partial(self._runtime.wait_log, pattern, timeout=timeout)
        )


class GuestShell:
    """Console input for a guest, sent from another thread's loop.

    ``run()`` and ``run_many()`` queue the lines and return at once; the guest
    receives them, in order, when its Controller's thread next runs. A failure
    to write them is raised by the next ``wait_log()`` or ``stop()``.
    """

    def __init__(self, runtime: GuestRuntime) -> None:
        self._runtime = runtime

    async def run(self, command: str) -> None:
        await self.run_many((command,))

    async def run_many(self, commands: Sequence[str]) -> None:
        self._runtime.controller.post(self._runtime.send_shell, tuple(commands))


class GuestRuntime:
    """The guest's processes and devices, owned by its Controller's loop."""

    def __init__(
        self,
        controller: BSController,
        *,
        state_dir: Path,
        log_dir: Path,
        processes: ProcessManager,
        kernel: Path,
        init: str | Path,
        label: str,
        wall_clock_start: datetime,
        rootfs: Path = Path("/"),
        log_subdir: Path | str | None = None,
    ) -> None:
        if not label or Path(label).name != label or label in {".", ".."}:
            raise ValueError("UML guest label must be a single path component")
        self.init = Path(init)
        if not self.init.is_absolute():
            raise ValueError(
                "UML init must be an absolute path within the guest rootfs"
            )
        self.rootfs = rootfs.resolve()
        self.state_dir = state_dir
        self.processes = processes
        self.controller = controller
        self.kernel = kernel.resolve()
        self.label = label
        self._wall_clock_start = wall_clock_start
        self.log_dir = log_dir / (
            log_subdir if log_subdir is not None else Path("uml") / label
        )
        self._calendar: TimeTravelCalendar | None = None
        self._scheduler: TimeTravelScheduler | None = None
        self._devices: GuestVirtio | None = None
        self._pipe: LogCapture | None = None
        self._proc: Proc | None = None
        self._failure: asyncio.Future[Exception] | None = None
        self._failure_reported = False
        self._shell_error: BaseException | None = None

    async def serve(self, channel: Channel) -> None:
        """Own the guest until its caller or Controller stops it."""
        try:
            self.boot(await self.controller.host_port())
            channel.send(None)
            stop_error = await channel.receive()
        except BaseException as error:
            self.close(error)
            raise
        self.close(stop_error)

    def boot(self, port: HostPort) -> None:
        """Boot the guest on the Controller's loop, with ``port`` as its HCI."""
        if self._calendar is not None:
            raise RuntimeError(f"{self.label}: UML guest is already started")
        loop = asyncio.get_running_loop()
        try:
            # The guest's sockets live in the simulation's socket directory, so
            # they need no absolute path or separate PHY device number.
            umid = f"uml-{self.controller.controller_dev_id}"
            self._failure = failure = loop.create_future()
            self._failure_reported = False

            def fail(error: Exception) -> None:
                if not failure.done():
                    failure.set_result(error)

            self._calendar = calendar = TimeTravelCalendar(
                self.state_dir / f"{umid}.tt",
                on_failure=fail,
                wall_clock_start=self._wall_clock_start,
            )
            calendar.listen()
            pipe = self._pipe = LogCapture.open(self.log_dir / f"{self.label}.log")
            self._devices = devices = GuestVirtio(
                self.state_dir,
                umid,
                port,
                pipe,
                on_input=calendar.devices_changed,
                on_failure=fail,
            )
            devices.listen()
            env = os.environ.copy()
            env["UML_RANDOM_SEED"] = str(zlib.crc32(self.label.encode()))
            self._proc = self.processes.spawn(
                self.label,
                self._command(calendar, devices, umid),
                cwd=self.state_dir,
                log_dir=self.log_dir,
                log_fh=pipe.log_fh,
                env=env,
            )
            self._scheduler = scheduler = TimeTravelScheduler(
                cast(SchedulerLoop, loop), calendar
            )
            calendar.connect(
                loop,
                now_ns=scheduler.now_ns,
                alive=self._proc.alive,
                devices=devices,
                on_ready=scheduler.io_ready,
            )
            scheduler.start()
        except BaseException as error:
            self.close(error)
            raise

    def send_shell(self, commands: Sequence[str]) -> None:
        """Write console lines in order; a failure is raised by the next wait."""
        try:
            self._write_console(commands)
        except RuntimeError as error:
            self._shell_error = self._shell_error or error

    def _write_console(self, commands: Sequence[str]) -> None:
        if self._devices is None or self._calendar is None:
            raise RuntimeError(f"{self.label}: shell input is not available")
        payload = "".join(
            command if command.endswith("\n") else f"{command}\n"
            for command in commands
        ).encode()
        try:
            self._devices.write_console(payload)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{self.label}: shell input is closed") from error
        self._calendar.devices_changed()

    def _raise_shell_error(self) -> None:
        error, self._shell_error = self._shell_error, None
        if error is not None:
            raise error

    def close(self, error: BaseException | None = None) -> None:
        """Stop the guest without returning to the loop.

        Raise the first failure not reported yet: the guest's own, a shutdown
        failure, or a console write failure. After ``error``, add it to the
        notes of ``error`` instead.
        """
        failure: BaseException | None = None
        if not self._failure_reported:
            if self._failure is not None and self._failure.done():
                failure = self._failure.result()
            elif self._proc is not None and not self._proc.alive():
                # Teardown can precede the calendar's socket-read callback.
                failure = EOFError(f"{self.label}: UML guest exited unexpectedly")
        try:
            self._close()
        except Exception as shutdown_error:
            if failure is None:
                failure = shutdown_error
            else:
                failure.add_note(f"{self.label}: cleanup failed: {shutdown_error}")
        if failure is None:
            failure, self._shell_error = self._shell_error, None
        if failure is None:
            return
        if error is None:
            raise failure
        error.add_note(
            f"{self.label}: guest shutdown also raised "
            f"{type(failure).__name__}: {failure}"
        )

    def _close(self) -> None:
        with ExitStack() as cleanup:
            if self._failure is not None and not self._failure.done():
                self._failure.set_result(
                    RuntimeError(f"{self.label}: UML guest stopped")
                )
            self._failure = None
            if self._pipe is not None:
                cleanup.callback(self._pipe.stop)
                self._pipe = None
            if self._devices is not None:
                cleanup.callback(self._devices.close)
                self._devices = None
            if self._calendar is not None:
                calendar, self._calendar = self._calendar, None
                # UML panics on calendar EOF. Stop it synchronously before
                # closing the socket and returning to the event loop.
                cleanup.callback(calendar.close)
            if self._scheduler is not None:
                cleanup.callback(self._scheduler.stop)
                self._scheduler = None
            if self._proc is not None:
                proc, self._proc = self._proc, None
                self.processes.stop(proc)

    async def wait_log(self, pattern: str, *, timeout: float = 30.0) -> str:
        self._raise_shell_error()
        failure = self._failure
        if self._pipe is None or failure is None:
            raise RuntimeError(f"{self.label}: not started yet")
        log = asyncio.create_task(self._pipe.wait_log(pattern, timeout=timeout))
        try:
            done, _ = await asyncio.wait(
                (log, failure), return_when=asyncio.FIRST_COMPLETED
            )
            if failure in done:
                if failure is self._failure:
                    self._failure_reported = True
                raise failure.result()
            return log.result()
        finally:
            if log.done():
                if not log.cancelled():
                    log.exception()
            else:
                log.cancel()
                with suppress(asyncio.CancelledError):
                    await log

    def _command(
        self, calendar: TimeTravelCalendar, devices: GuestVirtio, umid: str
    ) -> list[str | Path]:
        return [
            self.kernel,
            "mem=256M",
            "root=/dev/root",
            "rootfstype=hostfs",
            f'rootflags="{self.rootfs}"',
            "ro",
            # UML joins its arguments into one kernel command line, so a
            # checkout path with spaces needs the kernel's quotes.
            f'init="{self.init}"',
            f"time-travel=ext:{calendar.path.name}",
            "con=null",
            # Keep host stdout available for low-level UML diagnostics.
            "con0=fd:0,fd:1",
            "console=hvc0",
            *devices.arguments,
            f"umid={umid}",
            "uml_dir=.",
        ]


__all__ = ["GuestRuntime", "GuestShell", "UmlGuest"]
