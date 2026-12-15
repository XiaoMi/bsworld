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
"""Run Bluetooth Hosts on a shared PHY and simulation clock.

The test configures and starts the topology on wall time. Then
``topo.run(main)`` runs ``main()`` in the simulation thread, on the topology
clock. Each Host runs in its Controller's thread; ``main()`` opens and drives
them through messages between the threads.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import TYPE_CHECKING, TypeVar

from bsclock import AsyncioSimulationEventLoop

from .backends.babblesim import BabbleSimBackend
from .devices.bscontroller import BSController
from .env import Env
from .interference import (
    BurstInterference,
    ChannelAttenuation,
    InterferenceRef,
    InterferenceSource,
    InterfType,
    PathEndpoint,
    PlaybackInterference,
    StaticAttenuation,
    TimedAttenuation,
    WlanConfigSet,
    WlanInterference,
)
from .log import close_log_file, open_log_file
from .runtime.proc import ProcessManager

if TYPE_CHECKING:
    from bsclock import SimulationClock
    from bscontroller import ControllerConfig

    from .uml.guest import UmlGuest

SIMULATION_MAX_IDLE_STEP_US = 100_000

T = TypeVar("T")


@dataclass
class BluetoothTopology:
    env: Env
    sim_id: str
    test_log_dir: Path
    pm: ProcessManager = field(default_factory=ProcessManager)
    bsim: BabbleSimBackend = field(init=False)
    _runtime_dir: TemporaryDirectory[str] = field(init=False, repr=False)
    _clock: SimulationClock | None = field(default=None, init=False, repr=False)
    _simulation_thread: Thread | None = field(default=None, init=False, repr=False)
    _simulation_loop: AsyncioSimulationEventLoop | None = field(
        default=None, init=False, repr=False
    )
    _main_task: asyncio.Task | None = field(default=None, init=False, repr=False)
    _cancelling: bool = field(default=False, init=False, repr=False)
    # The UML guests that main() has started; used only in the simulation thread.
    _uml_guests: list[UmlGuest] = field(default_factory=list, init=False, repr=False)
    _lifecycle_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )
    _started: bool = field(default=False, init=False)
    _startup_task: asyncio.Task[SimulationClock] | None = field(
        default=None, init=False, repr=False
    )
    _shutdown_task: asyncio.Task[None] | None = field(
        default=None, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self.env.out_dir.mkdir(parents=True, exist_ok=True)
        self.test_log_dir.mkdir(parents=True, exist_ok=True)
        # Keep the Host and Guest Unix socket paths short.
        self._runtime_dir = TemporaryDirectory(prefix="bsw-", dir="/tmp")
        try:
            self.bsim = BabbleSimBackend(
                self.env,
                self.sim_id,
                socket_dir=Path(self._runtime_dir.name),
                log_dir=self.test_log_dir,
            )
        except BaseException:
            self._runtime_dir.cleanup()
            raise

    # ------------- controller registration -------------

    def _ensure_configurable(self) -> None:
        if self._started:
            raise RuntimeError("cannot modify a topology after it has started")
        if self._shutdown_task is not None or self._lifecycle_lock.locked():
            raise RuntimeError(
                "cannot modify a topology during or after a state change"
            )

    def add_controller(
        self,
        *,
        public_address: str | None = None,
        log_subdir: Path | str | None = None,
        config: ControllerConfig | None = None,
        inbox_poll_us: int | None = None,
    ) -> BSController:
        """Allocate a BSController for one Bluetooth Host.

        The Host runs in the Controller's thread. ``inbox_poll_us`` bounds how
        long messages from ``main()`` wait for that thread; it defaults to
        ``bscontroller.DEFAULT_INBOX_POLL_US``.
        """
        self._ensure_configurable()
        log_path = (
            Path(log_subdir)
            if log_subdir is not None
            else Path("controllers") / f"hci{len(self.bsim.controllers)}"
        )
        return self.bsim.add_controller(
            public_address=public_address,
            snoop_dir=self.test_log_dir / log_path,
            config=config,
            inbox_poll_us=inbox_poll_us,
        )

    def _attach_uml_guest(self, guest: UmlGuest) -> None:
        """Check that ``main()`` may start the guest now; track it until it stops."""
        if guest.controller not in self.bsim.controllers:
            raise ValueError(
                f"{guest.label}: Controller does not belong to this topology"
            )
        loop = self._simulation_loop
        if loop is None or asyncio.get_running_loop() is not loop:
            raise RuntimeError(f"{guest.label}: start the guest inside topo.run(main)")
        if any(other.label == guest.label for other in self._uml_guests):
            raise ValueError(f"{guest.label}: UML guest label is already in use")
        if any(other.controller is guest.controller for other in self._uml_guests):
            raise ValueError(f"{guest.label}: Controller is already attached to a Host")
        self._uml_guests.append(guest)

    def _detach_uml_guest(self, guest: UmlGuest) -> None:
        if guest in self._uml_guests:
            self._uml_guests.remove(guest)

    # ------------- interference -------------

    def set_channel_attenuation(
        self,
        *,
        default_db: float = 60.0,
        extra_db: float = 0.0,
        matrix_file: "Path | None" = None,
        static_paths: "list[StaticAttenuation[PathEndpoint]] | None" = None,
        timed_paths: "list[TimedAttenuation[PathEndpoint]] | None" = None,
    ) -> None:
        """Configure PHY channel attenuation (multiatt model).

        Use static_paths for fixed per-path attenuation and timed_paths for
        dynamic per-path attenuation that varies over simulation time.
        """
        self._ensure_configurable()
        self.bsim.channel_attenuation = ChannelAttenuation(
            default_attenuation_db=default_db,
            extra_attenuation_db=extra_db,
            matrix_file=matrix_file,
            static_paths=list(static_paths or ()),
            timed_paths=list(timed_paths or ()),
        )

    def add_burst_interference(
        self,
        center_freq_mhz: float,
        *,
        power_dbm: float = 20.0,
        interf_type: InterfType = "CW",
        windows: "list[tuple[int, int]] | None" = None,
        rand_seed: "int | None" = None,
    ) -> InterferenceRef:
        """Inject a burst interferer at the given frequency.

        windows: list of (start_us, end_us) pairs; omit for full-simulation
        interference.
        """
        return self._add_interference_source(
            BurstInterference(
                center_freq_mhz=center_freq_mhz,
                power_dbm=power_dbm,
                interf_type=interf_type,
                windows=windows or [],
                rand_seed=rand_seed,
            )
        )

    def add_wlan_interference(
        self,
        *,
        channel: "int | None" = None,
        center_freq_mhz: "float | None" = None,
        power_dbm: float = 20.0,
        config_set: WlanConfigSet = "5",
        mod_type: InterfType = "WLAN",
        windows: "list[tuple[int, int]] | None" = None,
        rand_seed: "int | None" = None,
    ) -> InterferenceRef:
        """Inject a WLAN activity model interferer.

        Specify either channel (1-14) or center_freq_mhz.
        """
        return self._add_interference_source(
            WlanInterference(
                channel=channel,
                center_freq_mhz=center_freq_mhz,
                power_dbm=power_dbm,
                config_set=config_set,
                mod_type=mod_type,
                windows=windows or [],
                rand_seed=rand_seed,
            )
        )

    def add_playback_interference(self, input_file: "Path | str") -> InterferenceRef:
        """Replay recorded interference from BabbleSim CSV dumps.

        The prefix identifies the .Txv2.csv, .Rxv2.csv, .RSSI.csv and .CCA.csv files.
        """
        return self._add_interference_source(
            PlaybackInterference(input_file=Path(input_file))
        )

    def _add_interference_source(self, source: InterferenceSource) -> InterferenceRef:
        self._ensure_configurable()
        return self.bsim.add_interference_source(source)

    # ------------- start / run / stop -------------

    async def start(self) -> None:
        """Start the PHY and the Controllers once, on wall time."""
        async with self._lifecycle_lock:
            if self._shutdown_task is not None:
                raise RuntimeError("cannot start a stopped topology")
            if self._started:
                return
            try:
                open_log_file(self.test_log_dir / "bsworld.log")
                self.pm.install_signal_handlers()
                self._startup_task = asyncio.create_task(
                    asyncio.to_thread(self.bsim.start)
                )
                self._clock = await asyncio.shield(self._startup_task)
            except BaseException as exc:
                try:
                    await self._wait_for_shutdown()
                except Exception as cleanup_error:
                    exc.add_note(f"topology cleanup failed: {cleanup_error}")
                raise
            self._started = True
            self._startup_task = None

    async def run(self, main: Callable[[], Awaitable[T]]) -> T:
        """Run ``main()`` in the simulation thread and return its result.

        ``main()`` runs in an ``AsyncioSimulationEventLoop`` on the topology clock.
        Its idle step is at most ``SIMULATION_MAX_IDLE_STEP_US`` microseconds.
        Open and drive the Hosts inside it. Its exception propagates to the
        caller. A topology runs once.
        """
        clock = self._clock
        if not self._started or clock is None:
            raise RuntimeError("start the topology before running it")
        if self._simulation_thread is not None:
            raise RuntimeError("a topology runs only once")
        result: Future[T] = Future()
        self._simulation_thread = Thread(
            target=self._simulate,
            args=(clock, main, result),
            name=f"simulation:{self.sim_id}",
        )
        self._simulation_thread.start()
        try:
            return await asyncio.wrap_future(result)
        except asyncio.CancelledError:
            self._cancel_simulation()
            raise

    def _simulate(
        self,
        clock: SimulationClock,
        main: Callable[[], Awaitable[T]],
        result: Future[T],
    ) -> None:
        result.set_running_or_notify_cancel()
        try:
            with asyncio.Runner(
                loop_factory=partial(
                    AsyncioSimulationEventLoop, clock, SIMULATION_MAX_IDLE_STEP_US
                )
            ) as runner:
                loop = runner.get_loop()
                assert isinstance(loop, AsyncioSimulationEventLoop)
                self._simulation_loop = loop
                value = runner.run(self._run_main(main))
        except BaseException as error:  # noqa: BLE001 - reported to run().
            result.set_exception(error)
        else:
            result.set_result(value)

    async def _run_main(self, main: Callable[[], Awaitable[T]]) -> T:
        self._main_task = asyncio.current_task()
        error: BaseException | None = None
        try:
            if self._cancelling:
                raise asyncio.CancelledError
            return await main()
        except BaseException as failure:
            error = failure
            raise
        finally:
            if self._uml_guests:
                await self._finish_uml_guests(error)

    async def _finish_uml_guests(self, error: BaseException | None) -> None:
        closing = asyncio.create_task(self._stop_uml_guests())
        try:
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError as cancelled:
                try:
                    await closing
                except BaseException as cleanup_error:
                    cancelled.add_note(f"UML guest shutdown failed: {cleanup_error!r}")
                raise
        except BaseException as cleanup_error:
            if error is None:
                raise
            error.add_note(f"UML guest shutdown also failed: {cleanup_error!r}")

    async def _stop_uml_guests(self) -> None:
        # Guests left open by main() stop while their clocks still run.
        failures: list[Exception] = []
        # Stopping a guest detaches it from the list.
        for guest in tuple(reversed(self._uml_guests)):
            try:
                await guest.stop()
            except Exception as exc:
                failures.append(exc)
        _raise_failures(failures, "UML guest shutdown failed")

    def _cancel_simulation(self) -> None:
        # main() checks the flag after publishing its task, so one side sees
        # the other even if run() is cancelled while the thread starts.
        if self._cancelling:
            return
        self._cancelling = True
        loop, task = self._simulation_loop, self._main_task
        if loop is not None and task is not None:
            with suppress(RuntimeError):  # The loop has already closed.
                loop.call_soon_threadsafe(task.cancel)

    async def stop(self) -> None:
        """End the simulation thread, then stop the Controllers and the PHY."""
        async with self._lifecycle_lock:
            await self._wait_for_shutdown()

    async def _wait_for_shutdown(self) -> None:
        if self._shutdown_task is None:
            self._started = False
            self._shutdown_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._shutdown_task)

    async def _shutdown(self) -> None:
        if self._startup_task is not None:
            # A blocking start may still be opening resources after its caller
            # is cancelled. Finish that handover before closing any of them.
            await asyncio.gather(self._startup_task, return_exceptions=True)
            self._startup_task = None
        thread = self._simulation_thread
        if thread is not None:
            self._cancel_simulation()
            await asyncio.to_thread(thread.join)
        with ExitStack() as cleanup:
            cleanup.callback(close_log_file)
            cleanup.callback(self._runtime_dir.cleanup)
            cleanup.callback(self.pm.restore_signal_handlers)
            await asyncio.to_thread(self._stop_simulation)

    def _stop_simulation(self) -> None:
        with ExitStack() as cleanup:
            cleanup.callback(self.pm.cleanup)
            self.bsim.finish()


def _raise_failures(failures: list[Exception], message: str) -> None:
    if len(failures) == 1:
        raise failures[0]
    if failures:
        raise ExceptionGroup(message, failures)
