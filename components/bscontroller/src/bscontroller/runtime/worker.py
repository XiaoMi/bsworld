# Adapted for the independent BSController package.
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Thread-owned Controllers and H4 sockets, with optional in-process HCI handoff."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import AsyncExitStack, ExitStack
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread

from bs2g4phy import PhyEndpoint

from bscontroller.config import ConfigSource, ControllerConfig
from bscontroller.hci.backend import RadioBackend
from bscontroller.hci.controller import Controller
from bscontroller.hci.snoop import BtsnoopWriter
from bscontroller.hci.transport import H4Server
from bscontroller.radio.babblesim import BabbleSimRadio
from bscontroller.radio.base import PHY_TIME_UNITS_PER_SECOND, AirPacket
from bscontroller.radio.capture import PcapngWriter
from bscontroller.runtime.capture import EllisysCapture
from bscontroller.runtime.event_loop import DEFAULT_MAX_STEP_US, ControllerEventLoop


class _ControllerOutput:
    def __init__(self, worker):
        self.worker = worker

    def on_packet(self, packet: bytes) -> None:
        if self.worker.sink is not None:
            self.worker._host_loop.call_soon_threadsafe(
                self.worker.sink.on_packet, packet
            )


# Wall-clock watchdog for terminating the worker thread.
RADIO_WORKER_JOIN_TIMEOUT_SECONDS = 5.0


class RadioControllerWorker:
    """An HCI source/sink whose Controller is constructed and used in one thread.

    Exported as ``bscontroller.RadioController``. Construct it inside a running
    asyncio event loop; that loop receives in-process Host output and
    ``terminated``.

    Socket mode owns H4 reads and writes in the Controller loop. Without a socket,
    in-process Host input is consumed between radio steps through a packet queue.

    Parameters:
        name: Controller name used in logs and to select the ``controllers``
            entry of a configuration mapping or file.
        public_address: Public address in ``AA:BB:CC:DD:EE:FF`` format. Give
            each Controller that uses its public address a distinct one.
        max_step_us: Positive maximum idle clock step in microseconds
            (BSClock ``DEFAULT_MAX_STEP_US``, 1,000 µs); otherwise ``ValueError``.
        hci_snoop_file: Path for an HCI BTSnoop capture, or ``None``.
        rf_pcap_file: Path for this Controller's radio PCAPNG capture, or ``None``.
        ellisys_capture: Shared ``EllisysCapture`` for simulation-wide TX records.
        hci_socket: Unix-socket path for one external H4 Host. ``None`` selects
            an in-process Host, see ``set_packet_sink()`` and ``on_packet()``.
        config: A ``ControllerConfig``, a ``{defaults, controllers}`` mapping,
            a JSON file path, or ``None`` for the built-in defaults; see
            ``ControllerConfig.resolve``.
        tx_filter: Optional ``Callable[[bytes], bytes]`` that replaces each
            outgoing PDU before CRC generation, radio transmission and capture.

    ``terminated`` is a future on the constructing loop that completes when the
    worker thread exits, including on failure. Await ``close()`` to join the
    thread and raise any worker error.

    ``RadioSession`` normally reserves endpoints and starts the workers. For a
    caller-managed topology, reserve endpoints with ``simulation.add_device()``
    before entering the ``PhySimulation`` context, ``await start(endpoint)``
    for each Controller, connect the other participants, then
    ``await simulation.synchronize()``. Close the Controllers before leaving the
    PHY context.
    """

    def __init__(
        self,
        name: str,
        public_address: str = '00:00:00:00:00:00',
        *,
        max_step_us: int = DEFAULT_MAX_STEP_US,
        hci_snoop_file: Path | None = None,
        rf_pcap_file: Path | None = None,
        ellisys_capture: EllisysCapture | None = None,
        hci_socket: Path | None = None,
        config: ConfigSource = None,
        tx_filter: Callable[[bytes], bytes] | None = None,
    ):
        if max_step_us <= 0:
            raise ValueError('max_step_us must be positive')
        self.name = name
        # Mappings and files select their ``controllers`` entry by this name.
        self.config = ControllerConfig.resolve(config, name)
        self.public_address = public_address
        self.max_step_us = max_step_us
        self.hci_snoop_file = hci_snoop_file
        self.rf_pcap_file = rf_pcap_file
        self.ellisys_capture = ellisys_capture
        self.tx_filter = tx_filter
        self.hci_socket = Path(hci_socket) if hci_socket is not None else None
        self.sink = None
        self._input: SimpleQueue[bytes] | None = (
            SimpleQueue() if self.hci_socket is None else None
        )
        self._ready: Future[None] = Future()
        self._result: Future[None] = Future()
        self._stopping = Event()
        self._thread: Thread | None = None
        self._loop: ControllerEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._host_loop = asyncio.get_running_loop()
        self.terminated: asyncio.Future[None] = self._host_loop.create_future()

    def set_packet_sink(self, sink) -> None:
        """Attach an in-process Host before ``start()``.

        The Controller delivers each outgoing H4 packet, including its type
        byte, through ``sink.on_packet(packet)`` on the constructing event loop.
        Socket Controllers raise ``RuntimeError``.
        """
        if self.hci_socket is not None:
            raise RuntimeError('socket Controllers use their H4 endpoint')
        if self._thread is not None:
            raise RuntimeError('attach the Host before starting the Controller')
        self.sink = sink

    def on_packet(self, packet: bytes) -> None:
        """Queue one complete H4 packet from an in-process Host.

        The worker handles queued packets between radio steps once its radio
        has synchronized with the PHY. Socket Controllers raise ``RuntimeError``;
        send their packets over the socket.
        """
        if self._input is None:
            raise RuntimeError(
                'socket Controllers receive HCI through their H4 endpoint'
            )
        self._input.put(bytes(packet))

    async def start(self, endpoint: PhyEndpoint) -> None:
        """Start the worker thread once on a reserved PHY endpoint.

        Returns when the Unix socket is listening, or, for an in-process Host,
        when the radio has connected to the PHY. A second call raises
        ``RuntimeError``.
        """
        if self._thread is not None:
            raise RuntimeError('Controller worker is already started')
        self._thread = Thread(
            target=self._run, args=(endpoint,), name=f'radio:{self.name}'
        )
        self._thread.start()
        # Shield the cross-thread Future so cancellation cannot race set_result().
        await asyncio.shield(asyncio.wrap_future(self._ready))

    def _run(self, endpoint: PhyEndpoint) -> None:
        try:
            if sys.version_info < (3, 11):
                raise RuntimeError('radio workers require Python 3.11 or newer')
            with asyncio.Runner(
                loop_factory=partial(ControllerEventLoop, self.max_step_us)
            ) as runner:
                loop = runner.get_loop()
                assert isinstance(loop, ControllerEventLoop)
                self._loop = loop
                runner.run(self._drive(endpoint))
        except asyncio.CancelledError:
            self._ready.cancel()
            self._result.set_result(None)
        except BaseException as error:  # noqa: BLE001 - report thread failure to owner.
            if not self._ready.done():
                self._ready.set_exception(error)
            self._result.set_exception(error)
        else:
            self._result.set_result(None)
        finally:
            self._host_loop.call_soon_threadsafe(self._terminate)

    def _terminate(self) -> None:
        if not self.terminated.done():
            self.terminated.set_result(None)

    def _handle_input(self, controller: Controller) -> None:
        assert self._input is not None
        while True:
            try:
                packet = self._input.get_nowait()
            except Empty:
                return
            controller.on_packet(packet)

    async def _receive_hci(self, controller: Controller) -> None:
        while True:
            await asyncio.sleep(self.max_step_us / PHY_TIME_UNITS_PER_SECOND)
            self._handle_input(controller)

    async def _advance_radio(
        self, radio: BabbleSimRadio, backend: RadioBackend
    ) -> None:
        try:
            while True:
                await backend.link.advance_to_us(radio.now_us + self.max_step_us)
        finally:
            # An interrupted PHY request can already have closed the connection.
            self._loop.unbind_clock()

    async def _drive(self, radio_endpoint: PhyEndpoint) -> None:
        loop = self._loop
        assert loop is not None
        self._task = asyncio.current_task()
        radio = BabbleSimRadio()
        radio.tx_filter = self.tx_filter
        with ExitStack() as resources:
            resources.callback(radio.close)
            pcap = None
            if self.rf_pcap_file is not None:
                self.rf_pcap_file.parent.mkdir(parents=True, exist_ok=True)
                pcap = PcapngWriter(
                    resources.enter_context(self.rf_pcap_file.open('wb'))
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
                    BtsnoopWriter(self.hci_snoop_file, lambda: radio.now_us)
                )
                if self.hci_snoop_file is not None
                else None
            )
            backend = RadioBackend(radio)
            controller = Controller(
                self.name,
                backend=backend,
                public_address=self.public_address,
                host_sink=_ControllerOutput(self) if self.hci_socket is None else None,
                snoop=snoop,
                config=self.config,
            )
            async with AsyncExitStack() as endpoints:
                if self._stopping.is_set():
                    raise asyncio.CancelledError
                endpoints.callback(loop.unbind_clock)
                endpoint = None
                radio_ready = asyncio.Event()
                if self.hci_socket is not None:
                    endpoint = await endpoints.enter_async_context(
                        H4Server(controller, self.hci_socket, ready=radio_ready)
                    )
                    # Listen before PHY connection: external Hosts must be able
                    # to start and register while this worker is connecting.
                    self._ready.set_result(None)
                await radio.connect(radio_endpoint)
                if endpoint is None:
                    # The session must start every participant before the
                    # PHY can acknowledge this worker's startup barrier.
                    self._ready.set_result(None)
                await radio.synchronize()
                # Enable HCI handling only after binding the simulation clock.
                radio.bind_loop(loop)
                radio_ready.set()
                async with asyncio.TaskGroup() as tasks:
                    if endpoint is not None:
                        radio_task = tasks.create_task(
                            self._advance_radio(radio, backend)
                        )
                        try:
                            await endpoint.finished
                        finally:
                            loop.unbind_clock()
                            radio_task.cancel()
                    else:
                        input_task = tasks.create_task(self._receive_hci(controller))
                        try:
                            while True:
                                # The input task wakes an idle radio loop. Drain
                                # queued commands before choosing the next RF operation.
                                self._handle_input(controller)
                                await backend.link.advance_to_us(
                                    radio.now_us + self.max_step_us
                                )
                        finally:
                            loop.unbind_clock()
                            input_task.cancel()

    def _cancel_drive(self) -> None:
        self._loop.unbind_clock()
        self._task.cancel()

    async def close(self) -> None:
        """Stop the worker and release its radio, HCI and capture resources.

        Propagates any worker failure. Raises ``TimeoutError`` if the thread
        does not stop within ``RADIO_WORKER_JOIN_TIMEOUT_SECONDS`` (5 s).
        """
        if self._thread is None:
            self._terminate()
            return
        self._stopping.set()
        if (
            self._loop is not None
            and self._task is not None
            and self._thread.is_alive()
        ):
            try:
                self._loop.call_soon_threadsafe(self._cancel_drive)
                self._loop.interrupt()
            except RuntimeError:
                if not self._loop.is_closed():
                    raise
        await asyncio.to_thread(self._thread.join, RADIO_WORKER_JOIN_TIMEOUT_SECONDS)
        if self._thread.is_alive():
            raise TimeoutError(f'Controller thread did not stop: {self.name}')
        self._result.result()
