# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Serve H4 HCI on Unix sockets, for Hosts in other processes.

Each Controller serves one Host on its own socket, from a coroutine on the
Controller's loop that bridges the socket to ``host_port()``. Hosts in other
processes run on wall time and expect prompt replies, so the Controllers and
the PHY clock step every simulated millisecond. With ``--realtime``,
simulation time also follows wall-clock time, and BTSnoop and PCAPNG put
simulation time zero at the local time when the sample starts, unless
``--start-time`` sets another start.

Run it as ``python serve.py --hci-socket /tmp/radio.sock``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import select
import signal
import socket
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime
from functools import partial
from pathlib import Path

from bs2g4phy import ChannelAttenuation, PhySimulation
from bsclock import MICROSECONDS_PER_SECOND, AsyncioSimulationEventLoop, SimulationClock

from bscontroller import EllisysCapture, HostPort, RadioController, RadioSession
from bscontroller.capture_time import UNIX_EPOCH, capture_start_us
from bscontroller.hci import H4Parser

# Hosts on sockets wait at most this long for the Controllers to read them.
HOST_STEP_US = 1000
# Controller output a Host leaves unread beyond its socket buffer, in bytes.
OUTPUT_LIMIT_BYTES = 1 << 16
EOF_DRAIN_SECONDS = 1


@contextmanager
def listening(path: Path) -> Iterator[socket.socket]:
    """Listen on a new Unix socket at ``path``; remove it on exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise FileExistsError(f'HCI socket path already exists: {path}')
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(path))
        try:
            listener.listen()
            listener.setblocking(False)
            yield listener
        finally:
            path.unlink(missing_ok=True)
    finally:
        listener.close()


async def serve_hci(worker: RadioController, listener: socket.socket) -> None:
    """Serve ``worker``'s HCI to one Host on ``listener`` until it disconnects.

    Run it on the Controller's loop, as its Host: ``worker.call(serve_hci,
    worker, listener)``.
    """
    async with H4Server(await worker.host_port(), listener) as server:
        await server.finished


class H4Server:
    """Serve one Host on a listening Unix socket, ending when it disconnects.

    ``port`` is the Controller's Host transport. Output the Host does not
    read in time fails the session instead of growing without bound.
    """

    def __init__(self, port: HostPort, listener: socket.socket):
        self.port = port
        self.listener = listener
        self.finished = asyncio.get_running_loop().create_future()
        self.server = None
        self.transport = None
        self.task = None
        self._closing = False

    async def __aenter__(self):
        self._connection = self.port.attach(self)
        try:
            self.server = await asyncio.start_unix_server(
                self._accept, sock=self.listener
            )
        except BaseException:
            self._connection.close()
            raise
        return self

    def on_packet(self, packet: bytes):
        if self.transport is None or self.finished.done():
            return
        # The transport buffers what the socket cannot take at once.
        self.transport.write(packet)
        if self.transport.get_write_buffer_size() > OUTPUT_LIMIT_BYTES:
            self.finished.set_exception(
                RuntimeError('HCI Host is not draining Controller output')
            )
            self.transport.abort()

    async def _accept(self, reader, writer):
        # This endpoint belongs to one Host for its lifetime; do not let a late
        # connection replace the active one or revive an already finished server.
        if self._closing or self.transport is not None or self.finished.done():
            writer.transport.abort()
            return
        self.transport = writer.transport
        self.task = asyncio.current_task()
        try:
            # A write failure or an abort for unread output also ends the read.
            parser = H4Parser(self._connection)
            while data := await reader.read(4096):
                parser.feed_data(data)
            if parser.buffer:
                raise ValueError('Host disconnected during an H4 packet')
            # EOF may be a half-close. Let queued Controller replies reach
            # the writer, then flush its buffer while the peer can still read.
            await asyncio.sleep(0)
            writer.close()
            async with asyncio.timeout(EOF_DRAIN_SECONDS):
                await writer.wait_closed()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if not self.finished.done():
                self.finished.set_exception(error)
        else:
            if not self.finished.done():
                self.finished.set_result(None)
        finally:
            # Release immediately on error, timeout, or cancellation, even if
            # the Host has stopped reading.
            if not writer.is_closing() or writer.transport.get_write_buffer_size():
                writer.transport.abort()

    async def __aexit__(self, exc_type, exc, traceback):
        # A connection accepted by asyncio may still have its callback queued.
        # Reject it when that callback runs during server.wait_closed().
        self._closing = True
        self._connection.close()
        if self.server is not None:
            self.server.close()
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.server is not None:
            await self.server.wait_closed()
        if self.finished.done() and not self.finished.cancelled():
            self.finished.exception()


class RealtimeEventLoop(AsyncioSimulationEventLoop):
    """An asyncio event loop that keeps simulation time at wall-clock time.

    Its ``idle()`` first waits until wall-clock time reaches the idle step's
    target; I/O that becomes ready meanwhile is handled at the current
    simulation time instead. A loop that falls behind continues from the
    current wall-clock time rather than catching up.
    """

    def __init__(self, clock: SimulationClock, max_idle_step_us: int = HOST_STEP_US):
        super().__init__(clock, max_idle_step_us)
        # Wall-clock time paired with a simulation time; set at the first step.
        self._origin: tuple[float, int] | None = None

    def idle(self, timeout_us: int | None) -> None:
        step_us = self.idle_step_us(timeout_us)
        if step_us and self._wait_for_wall_clock(self.clock.now_us + step_us):
            return
        super().idle(timeout_us)

    def _wait_for_wall_clock(self, target_us: int) -> bool:
        """Wait until wall-clock time reaches ``target_us``; True if I/O is first."""
        now = time.monotonic()
        if self._origin is None:
            self._origin = (now, self.clock.now_us)
        wall, simulated = self._origin
        due = wall + (target_us - simulated) / MICROSECONDS_PER_SECOND
        if due <= now:
            # Behind wall-clock time: continue from now instead of catching up.
            self._origin = (now, target_us)
            return False
        return self._wait_for_io(due - now)

    def _wait_for_io(self, timeout: float) -> bool:
        """Wait up to ``timeout`` wall-clock seconds; True if I/O became ready."""
        return bool(select.select([self.io_fileno()], [], [], timeout)[0])


def controller_addresses(first: str, count: int) -> list[str]:
    """Return count public addresses, counting up from first."""
    octets = first.split(':')
    if len(octets) != 6 or not all(len(octet) == 2 for octet in octets):
        raise ValueError(f'invalid Bluetooth address: {first}')
    base = int(''.join(octets), 16)
    if base + count > 1 << 48:
        raise ValueError(
            f'{count} addresses starting at {first} exceed FF:FF:FF:FF:FF:FF'
        )
    return [
        ':'.join(f'{base + index:012X}'[i : i + 2] for i in range(0, 12, 2))
        for index in range(count)
    ]


async def serve_hosts(controllers, listeners) -> None:
    """Serve every Controller's Host until all of them disconnect, or SIGTERM."""
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        await asyncio.gather(
            *(
                controller.call(serve_hci, controller, listener)
                for controller, listener in zip(controllers, listeners)
            )
        )
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def serve(args, capture, *, wall_clock_start: datetime) -> None:
    addresses = controller_addresses(args.address, len(args.hci_socket))
    controllers = [
        RadioController(
            f'hci{index}',
            address,
            inbox_poll_us=HOST_STEP_US,
            config=args.config,
            hci_snoop_file=args.log_dir / f'hci{index}.btsnoop' if capture else None,
            rf_pcap_file=args.log_dir / f'radio{index}.pcapng' if capture else None,
            wall_clock_start=wall_clock_start,
            ellisys_capture=capture,
        )
        for index, address in enumerate(addresses)
    ]
    simulation = PhySimulation(
        args.sim_id,
        directory=args.bsim_dir,
        log_dir=args.log_dir,
        channel=ChannelAttenuation(default_attenuation_db=45),
    )
    loop = RealtimeEventLoop if args.realtime else AsyncioSimulationEventLoop
    with ExitStack() as sockets:
        # Hosts may connect while the PHY starts; the backlog keeps them.
        listeners = [sockets.enter_context(listening(path)) for path in args.hci_socket]
        with RadioSession(simulation, controllers) as session:
            for controller, path in zip(controllers, args.hci_socket):
                print(
                    f'{controller.name} {controller.public_address} on {path}',
                    flush=True,
                )
            with asyncio.Runner(
                loop_factory=partial(loop, session.clock, HOST_STEP_US)
            ) as runner:
                runner.run(serve_hosts(controllers, listeners))


def capture_wall_clock_start(realtime: bool, value: str | None = None) -> datetime:
    """Choose one wall-clock start for this sample's BTSnoop and PCAPNG files."""
    if value is None:
        return datetime.now().astimezone() if realtime else UNIX_EPOCH
    start = datetime.fromisoformat(value)
    capture_start_us(start)
    return start


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Run Controllers on one PHY, each serving H4 HCI on a socket'
    )
    parser.add_argument(
        '--bsim-dir',
        type=Path,
        help='BabbleSim build output (default: BSIM_OUT_PATH)',
    )
    parser.add_argument('--sim-id', default=None)
    parser.add_argument('--log-dir', type=Path)
    parser.add_argument(
        '--capture-air',
        action='store_true',
        help='write Ellisys, PCAPNG and HCI BTSnoop captures to --log-dir',
    )
    parser.add_argument(
        '--start-time',
        help='capture start as an ISO 8601 datetime with a UTC offset',
    )
    parser.add_argument(
        '--hci-socket',
        type=Path,
        nargs='+',
        required=True,
        help='Unix socket of each Controller; give several paths for several',
    )
    parser.add_argument(
        '--address',
        default='F0:F1:F2:F3:F4:01',
        help='public address of the first Controller; the others count up from it',
    )
    parser.add_argument(
        '--config',
        type=Path,
        help='JSON Controller configuration; Controllers are named hci0, hci1, '
        '... in its "controllers" object',
    )
    parser.add_argument(
        '--realtime',
        action='store_true',
        help='keep simulation time at wall-clock time, for Hosts with real timers',
    )
    args = parser.parse_args()
    if len(set(args.hci_socket)) != len(args.hci_socket):
        parser.error('each Controller needs its own --hci-socket')
    if args.config is not None and not args.config.is_file():
        parser.error(f'configuration file not found: {args.config}')
    try:
        controller_addresses(args.address, len(args.hci_socket))
    except ValueError as error:
        parser.error(str(error))
    try:
        start = capture_wall_clock_start(args.realtime, args.start_time)
    except ValueError as error:
        parser.error(f'--start-time: {error}')
    args.sim_id = args.sim_id or ('bscontroller_' + uuid.uuid4().hex[:12])
    args.log_dir = args.log_dir or Path('/tmp') / args.sim_id
    logging.basicConfig(level=logging.WARNING)
    if args.capture_air:
        print(
            f'BTSnoop and PCAPNG start at {start.isoformat()} in {args.log_dir}',
            flush=True,
        )
    capture = (
        EllisysCapture(args.log_dir / 'ellisys.bttrp')
        if args.capture_air
        else nullcontext()
    )
    try:
        with capture as trace:
            serve(args, trace, wall_clock_start=start)
    except asyncio.CancelledError:
        return
    except KeyboardInterrupt:
        parser.exit(130)
    except (ValueError, FileExistsError, RuntimeError, TimeoutError, OSError) as error:
        parser.exit(1, f'serve: {error}\n')


if __name__ == '__main__':
    main()
