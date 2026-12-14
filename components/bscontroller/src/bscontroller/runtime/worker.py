# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Thread-owned Controllers, each with its Host in the same thread."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from contextlib import ExitStack
from datetime import datetime
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread
from typing import Any, TypeVar

from bs2g4phy import PhyEndpoint

from bscontroller.capture_time import UNIX_EPOCH, capture_start_us
from bscontroller.config import ConfigSource, ControllerConfig
from bscontroller.hci.backend import RadioBackend
from bscontroller.hci.controller import Controller
from bscontroller.hci.snoop import BtsnoopWriter
from bscontroller.radio.babblesim import BabbleSimRadio
from bscontroller.radio.base import PHY_TIME_UNITS_PER_SECOND, AirPacket
from bscontroller.radio.capture import PcapngWriter
from bscontroller.runtime.capture import EllisysCapture
from bscontroller.runtime.event_loop import ControllerEventLoop
from bscontroller.runtime.host import HostPort
from bscontroller.runtime.remote import RemoteCalls

T = TypeVar('T')

# Wall-clock watchdog for terminating the worker thread.
RADIO_WORKER_JOIN_TIMEOUT_SECONDS = 5.0
# The default inbox poll period: the Controller reads the messages of other
# threads at each multiple of it. Only those messages wait for it.
DEFAULT_INBOX_POLL_US = 100_000


class RadioController:
    """An HCI source/sink whose Controller is constructed and used in one thread.

    Starting and closing it happens on wall time and blocks; the Controller
    itself runs in its thread on the simulation time of its radio.

    The Host runs in this Controller's thread: start it with ``call()`` and
    connect it through ``host_port()``. Other threads reach that Host only
    through ``post()`` and ``call()``: their messages wait in an inbox that
    the Controller reads at its sync points, each multiple of the inbox poll
    period in simulation time.
    A Host in another process can still be served from this thread, for
    example by a coroutine that bridges a socket to ``host_port()``.

    Parameters:
        name: Controller name used in logs and to select the ``controllers``
            entry of a configuration mapping or file.
        public_address: Public address in ``AA:BB:CC:DD:EE:FF`` format. Give
            each Controller that uses its public address a distinct one.
        inbox_poll_us: Positive inbox poll period in microseconds. The
            Controller reads the messages of other threads at each multiple
            of it, its sync points; the period bounds their latency. Defaults
            to ``DEFAULT_INBOX_POLL_US``.
        hci_snoop_file: Path for an HCI BTSnoop capture, or ``None``.
        rf_pcap_file: Path for this Controller's radio PCAPNG capture, or ``None``.
        wall_clock_start: Datetime for simulation time zero in BTSnoop and
            PCAPNG. Defaults to the Unix epoch.
        ellisys_capture: Shared ``EllisysCapture`` for simulation-wide TX records.
        config: A ``ControllerConfig``, a ``{defaults, controllers}`` mapping,
            a JSON file path, or ``None`` for the built-in defaults; see
            ``ControllerConfig.resolve``.

    ``close()`` joins the thread and raises any worker error.

    ``RadioSession`` normally reserves endpoints and starts the workers. For a
    caller-managed topology, reserve endpoints with ``simulation.add_device()``
    before entering the ``PhySimulation`` context, ``start(endpoint)`` each
    Controller, connect the other participants, then
    ``simulation.synchronize()``. Close the Controllers before leaving the PHY
    context.
    """

    def __init__(
        self,
        name: str,
        public_address: str = '00:00:00:00:00:00',
        *,
        inbox_poll_us: int = DEFAULT_INBOX_POLL_US,
        hci_snoop_file: Path | None = None,
        rf_pcap_file: Path | None = None,
        wall_clock_start: datetime = UNIX_EPOCH,
        ellisys_capture: EllisysCapture | None = None,
        config: ConfigSource = None,
    ):
        if type(inbox_poll_us) is not int or inbox_poll_us <= 0:
            raise ValueError('inbox_poll_us must be a positive integer')
        self.name = name
        # Mappings and files select their ``controllers`` entry by this name.
        self.config = ControllerConfig.resolve(config, name)
        self.public_address = public_address
        self.inbox_poll_us = inbox_poll_us
        self.hci_snoop_file = hci_snoop_file
        self.rf_pcap_file = rf_pcap_file
        self._capture_start_us = capture_start_us(wall_clock_start)
        self.ellisys_capture = ellisys_capture
        self._ready: Future[None] = Future()
        self._result: Future[None] = Future()
        self._stopping = Event()
        self._post_lock = Lock()
        self._thread: Thread | None = None
        self._loop: ControllerEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._host_port: asyncio.Future[HostPort] | None = None
        self._inbox: SimpleQueue[tuple[Callable[..., object], tuple[Any, ...]]] = (
            SimpleQueue()
        )
        self._calls = RemoteCalls(self.post)

    async def host_port(self) -> HostPort:
        """Return the HCI attachment port on the Controller's loop."""
        if self._host_port is None or asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("await host_port() on the Controller's loop")
        return await asyncio.shield(self._host_port)

    def call(
        self, function: Callable[..., Awaitable[T]], *args: Any
    ) -> asyncio.Future[T]:
        """Run ``await function(*args)`` on the Controller's loop.

        Call it from another thread's running loop; await the returned future
        for the result or exception. The coroutine starts at the Controller's
        next sync point, where it reads its inbox. Cancelling the future
        cancels the coroutine; if the Controller stops first, the future
        raises ``RuntimeError``.
        """
        return asyncio.wrap_future(self._calls.start(partial(function, *args)))

    def post(self, function: Callable[..., object], *args: Any) -> None:
        """Queue ``function(*args)`` for the Controller's loop, without waiting.

        The Controller reads its inbox at its next sync point, the next
        multiple of ``inbox_poll_us`` in simulation time, so the call runs at
        most that much later, in posting order. A TX or RX in progress pauses
        there for the read.
        A callback exception goes to the Controller loop's exception handler.
        Posting before startup or after shutdown starts raises ``RuntimeError``.
        """
        with self._post_lock:
            if self._thread is None:
                raise RuntimeError('the Controller is not started')
            if self._stopping.is_set():
                raise RuntimeError('the Controller stopped')
            self._inbox.put((function, args))

    def _read_inbox(self) -> None:
        while True:
            try:
                function, args = self._inbox.get_nowait()
            except Empty:
                return
            try:
                function(*args)
            except (Exception, asyncio.CancelledError) as error:
                asyncio.get_running_loop().call_exception_handler(
                    {'message': 'Controller inbox callback failed', 'exception': error}
                )

    async def _poll_inbox(self) -> None:
        # Read at each sync point. The poll timer also bounds each wait, so
        # none outlasts the period.
        loop = asyncio.get_running_loop()
        period = self.inbox_poll_us
        while True:
            sync_us = (loop.now_us // period + 1) * period
            await asyncio.sleep((sync_us - loop.now_us) / PHY_TIME_UNITS_PER_SECOND)
            self._read_inbox()

    def start(self, endpoint: PhyEndpoint) -> None:
        """Start the worker thread once on a reserved PHY endpoint.

        Blocks until the radio has connected to the PHY and the loop exists. A
        second call raises ``RuntimeError``.
        """
        if self._thread is not None:
            raise RuntimeError('Controller worker is already started')
        self._thread = Thread(
            target=self._run, args=(endpoint,), name=f'radio:{self.name}'
        )
        self._thread.start()
        self._ready.result()

    def _run(self, endpoint: PhyEndpoint) -> None:
        radio: BabbleSimRadio | None = None
        failure: BaseException | None = None
        stopped = RuntimeError(f'Controller {self.name} stopped')
        try:
            radio = BabbleSimRadio(blocking=True)
            radio.connect(endpoint, stop=self._stopping)
            with (
                ExitStack() as resources,
                asyncio.Runner(
                    loop_factory=partial(
                        ControllerEventLoop, radio.clock, self.inbox_poll_us
                    )
                ) as runner,
            ):
                loop = runner.get_loop()
                assert isinstance(loop, ControllerEventLoop)
                self._loop = loop
                self._host_port = loop.create_future()
                radio.attach_loop(loop)
                # The session must start every participant before the PHY can
                # acknowledge this worker's startup barrier.
                self._ready.set_result(None)
                try:
                    if self._stopping.is_set():
                        raise asyncio.CancelledError
                    radio.synchronize(stop=self._stopping)
                    runner.run(self._drive(radio, resources))
                except (asyncio.CancelledError, InterruptedError):
                    raise
                except BaseException as error:
                    self._calls.stop(error)
                    raise
                finally:
                    with self._post_lock:
                        self._stopping.set()
                    self._calls.stop(stopped)
                    loop.finish()
        except (asyncio.CancelledError, InterruptedError):
            self._ready.cancel()
        except BaseException as error:  # noqa: BLE001 - report thread failure to owner.
            if not self._ready.done():
                self._ready.set_exception(error)
            failure = error
        finally:
            with self._post_lock:
                self._stopping.set()
            self._calls.stop(failure or stopped)
            if radio is not None:
                try:
                    radio.close()
                except BaseException as error:
                    if failure is None:
                        failure = error
                    else:
                        failure.add_note(f'closing the radio also failed: {error!r}')
            if failure is None:
                self._result.set_result(None)
            else:
                self._result.set_exception(failure)

    async def _drive(self, radio: BabbleSimRadio, resources: ExitStack) -> None:
        self._task = asyncio.current_task()
        pcap = None
        if self.rf_pcap_file is not None:
            self.rf_pcap_file.parent.mkdir(parents=True, exist_ok=True)
            pcap = PcapngWriter(
                resources.enter_context(self.rf_pcap_file.open('wb')),
                start_us=self._capture_start_us,
            )

        def record_air_packet(packet: AirPacket) -> None:
            if self.ellisys_capture is not None and packet.rssi is None:
                self.ellisys_capture.record_tx(packet)
            if pcap is not None:
                pcap.write(packet)

        if pcap is not None or self.ellisys_capture is not None:
            radio.on_air_packet = record_air_packet
        snoop = (
            resources.enter_context(
                BtsnoopWriter(
                    self.hci_snoop_file,
                    lambda: radio.now_us,
                    start_us=self._capture_start_us,
                )
            )
            if self.hci_snoop_file is not None
            else None
        )
        backend = RadioBackend(radio)
        controller = Controller(
            self.name,
            backend=backend,
            public_address=self.public_address,
            snoop=snoop,
            config=self.config,
        )
        if self._stopping.is_set():
            raise asyncio.CancelledError
        assert self._host_port is not None
        port = HostPort(controller)
        self._host_port.set_result(port)
        # Take the messages queued before the first grant. Later, the poll
        # task reads them, pausing the radio's work at its timer; the radio
        # work does not depend on the period.
        self._read_inbox()
        try:
            async with asyncio.TaskGroup() as tasks:
                poll = tasks.create_task(self._poll_inbox())
                try:
                    await backend.run()
                finally:
                    poll.cancel()
        finally:
            port._close()

    def _cancel_drive(self) -> None:
        if self._task is not None:
            self._task.cancel()

    def stop(self) -> None:
        """Ask the worker to stop at its next PHY request, without waiting.

        The PHY request in flight finishes first: a TX or RX that the PHY
        pauses then ends at once, which the device must answer before it
        disconnects. So stop every Controller, then release PHY time, for
        example by closing the Host clock, then ``close()`` them.
        """
        if self._thread is None:
            return
        with self._post_lock:
            self._stopping.set()
        loop = self._loop
        if loop is None or not self._thread.is_alive():
            return
        try:
            loop.call_soon_threadsafe(self._cancel_drive)
        except RuntimeError:
            if not loop.is_closed():
                raise

    def close(self) -> None:
        """Stop the worker and release its radio, HCI and capture resources.

        Blocks on wall time and propagates any worker failure. Raises
        ``TimeoutError`` if the thread does not stop within
        ``RADIO_WORKER_JOIN_TIMEOUT_SECONDS`` (5 s), for example while the PHY
        does not answer its request.
        """
        if self._thread is None:
            return
        self.stop()
        self._thread.join(RADIO_WORKER_JOIN_TIMEOUT_SECONDS)
        if self._thread.is_alive():
            raise TimeoutError(f'Controller thread did not stop: {self.name}')
        self._result.result()
