# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Upper Tester's runner at the IUT's HCI, in the IUT's thread.

It performs predefined HCI steps, ``async def steps(ut, *args)``, on the
IUT's loop and simulation time, from the IUT's next sync point, where it
reads its inbox, or from the IUT time the test sets
(``RemoteUpperTester.perform`` in hci_tester.py).
Steps use only their arguments and ``ut``, an ``UpperTester``, and return
their result to the test. Every packet of the Controller also reaches the
test. PROTOCOL.md explains the design.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import heapq
import itertools
from collections import defaultdict, deque

from bscontroller import hci
from tests.qualification.hci_rules import (
    HCI_REPLY_TIMEOUT_US,
    REPLIES,
    ErrorCode,
    is_reply,
    matcher,
    reply_parameters,
)


class UpperTester:
    """What Upper Tester steps see of the IUT: its HCI and its clock.

    ``event()`` and ``take()`` see the Controller's packets since the steps
    started, each once, except the replies to other runs' commands. A packet
    the steps take is theirs to check: the test no longer sees it in its
    events. With ``claim=False`` the steps only react to it, and the test
    still checks it.
    """

    def __init__(self, runner: UtRunner, run: UtRun):
        self._runner = runner
        self.run = run
        self._packets = deque()
        self._arrived = asyncio.Event()

    @property
    def now_us(self) -> int:
        """The IUT's simulation time."""
        return asyncio.get_running_loop().now_us

    def send(self, *packets) -> None:
        """Hand HCI packets to the Controller at once, in order."""
        self._runner.send(self, packets)

    async def request(self, command):
        """Send ``command``; return its reply, which only these steps see."""
        self._runner.send(self, (command,), own_reply=True)
        return await self.event(lambda event: is_reply(event, command))

    async def command(self, command, status=ErrorCode.SUCCESS):
        """Send ``command``; check its reply's status; return its parameters.

        ``status`` is the status, or a tuple of the statuses, it may have.
        """
        return reply_parameters(command, await self.request(command), status)

    def take(self, match, *, claim=True) -> hci.HCI_Packet | None:
        """Take the first packet that matches, if any, without waiting.

        ``match`` is a predicate, a packet type or a tuple of them.
        """
        predicate = matcher(match)
        for index, packet in enumerate(self._packets):
            if predicate(packet):
                del self._packets[index]
                if claim:
                    self._runner.claim(packet)
                return packet
        return None

    async def event(self, match, *, within_us=HCI_REPLY_TIMEOUT_US, claim=True):
        """Take the first packet that matches; wait for it up to ``within_us``."""
        packet = await self.event_until(match, self.now_us + within_us, claim=claim)
        assert packet is not None, (
            f'{self.run.name}: no matching HCI packet within {within_us} us'
        )
        return packet

    async def event_until(self, match, until_us: int, *, claim=True):
        """Take the first packet that matches; None if none comes by ``until_us``."""
        while (packet := self.take(match, claim=claim)) is None:
            if self.now_us >= until_us:
                return None
            self._arrived.clear()
            try:
                await asyncio.wait_for(
                    self._arrived.wait(), (until_us - self.now_us) / 1_000_000
                )
            except TimeoutError:
                pass
        return packet

    async def sleep_until(self, time_us: int) -> None:
        """Pass the IUT's time up to ``time_us``."""
        await asyncio.sleep(max(0, time_us - self.now_us) / 1_000_000)

    def _deliver(self, packet: hci.HCI_Packet) -> None:
        self._packets.append(packet)
        self._arrived.set()


class UtRun:
    """One run of Upper Tester steps, seen from the test.

    ``RemoteUpperTester.finish()`` waits for it and gives its result, or
    raises what it raised. ``sent`` and ``replies`` hold, on the tester's
    loop, the packets it sent and the replies to its commands, in order.
    ``at_us`` is the IUT time it was set to start at, or None for a run that
    starts at the IUT's next sync point. ``start_us`` and ``end_us`` are
    the IUT times it started and ended at: the runner sets them before the
    IUT's next PHY request, so the tester sees them once its PHY time passes
    them.
    """

    def __init__(self, name: str, at_us: int | None = None, check=None):
        self.name = name
        self.at_us = at_us
        # Applied to the steps' result on the tester's loop.
        self.check = check
        self.checked = False
        self.future = concurrent.futures.Future()
        self.sent = []
        self.replies = []
        self.start_us = None
        self.end_us = None

    @property
    def time_us(self) -> int | None:
        """The IUT time the run's result bears: when it ended."""
        return self.end_us

    def done(self) -> bool:
        return self.future.done()

    def result(self):
        """The steps' result, checked; raises what they raised."""
        self.checked = True
        result = self.future.result()
        return result if self.check is None else self.check(result)

    def __repr__(self):
        start = 'when read' if self.at_us is None else f'at {self.at_us} us'
        return f'<UtRun {self.name} {start}>'


class UtRunner:
    """The Upper Tester at the IUT's HCI, in the IUT's thread: it performs
    the tests' steps.

    It reports to ``sink``, the test's side, through ``post(function,
    *args)``, which runs a call on the tester's loop. Each packet of the
    Controller goes to ``sink.on_packet(packet, arrival, time_us, run)`` and
    to each active run; a reply to a run's command goes to that run only, and
    ``run`` names it. ``arrival`` numbers the packets in arrival order;
    ``time_us`` is the IUT time the Controller sent it at. What a run sends
    goes to ``sink.note_sent(run, packets)``, and the arrival of a packet a
    run took first to ``sink.claim(arrival)``.
    """

    def __init__(self, port, sink, post):
        self.connection = port.attach(self)
        self.sink = sink
        self.post = post
        self.active = []
        self.arrivals = 0
        self.claimed = set()
        self.awaiting = defaultdict(deque)
        # The task of each run that started, and the runs the test stopped,
        # also before they started.
        self.tasks = {}
        self.stopped = set()

    def start(self, run: UtRun, steps, args) -> None:
        """Start ``steps(ut, *args)`` now, on the IUT's loop, unless the test
        stopped the run before."""
        if run in self.stopped:
            run.future.cancel()
            return
        loop = asyncio.get_running_loop()
        run.start_us = loop.now_us
        ut = UpperTester(self, run)

        async def perform():
            self.active.append(ut)
            try:
                return await steps(ut, *args)
            finally:
                self.active.remove(ut)

        task = self.tasks[run] = loop.create_task(perform())
        task.add_done_callback(lambda task: self._finished(run, task))

    def stop(self, run: UtRun) -> None:
        """Stop ``run``; one not started yet does not start."""
        self.stopped.add(run)
        if (task := self.tasks.get(run)) is not None:
            task.cancel()

    @staticmethod
    def _finished(run: UtRun, task: asyncio.Task) -> None:
        # The IUT's time is the run's end.
        run.end_us = asyncio.get_running_loop().now_us
        if task.cancelled():
            run.future.cancel()
        elif (error := task.exception()) is not None:
            run.future.set_exception(error)
        else:
            run.future.set_result(task.result())

    def on_packet(self, packet: bytes) -> None:
        arrival = self.arrivals
        self.arrivals += 1
        time_us = asyncio.get_running_loop().now_us
        event = hci.HCI_Packet.from_bytes(packet)
        event.arrival, event.time_us = arrival, time_us
        owner = None
        if isinstance(event, REPLIES):
            pending = self.awaiting.get(event.command_opcode)
            if pending:
                owner = pending.popleft()
                if not pending:
                    del self.awaiting[event.command_opcode]
        self.post(
            self.sink.on_packet,
            packet,
            arrival,
            time_us,
            owner.run if owner is not None else None,
        )
        if owner is not None:
            if owner in self.active:
                owner._deliver(event)
            return
        for ut in self.active:
            ut._deliver(event)

    def claim(self, packet) -> None:
        """Tell the test that a run took ``packet``, if first."""
        arrival = getattr(packet, 'arrival', None)
        if arrival is not None and arrival not in self.claimed:
            self.claimed.add(arrival)
            self.post(self.sink.claim, arrival)

    def send(self, ut: UpperTester, packets, *, own_reply=False) -> None:
        """Hand ``packets`` of ``ut``'s run to the Controller; with
        ``own_reply``, the reply to its command goes to that run only."""
        packets = [bytes(packet) for packet in packets]
        self.post(self.sink.note_sent, ut.run, packets)
        # The Controller delivers each HCI packet in a callback of its own,
        # so the packets go in at once, as from a Host on the IUT.
        for packet in packets:
            if len(packet) >= 4 and packet[0] == hci.HCI_COMMAND_PACKET:
                opcode = int.from_bytes(packet[1:3], 'little')
                self.awaiting[opcode].append(ut if own_reply else None)
            self.connection.on_packet(packet)


class UtInbox:
    """Hand the test's requests to the Upper Tester.

    ``post(None, function, *args)`` runs ``function(*args)`` on the IUT's
    loop at its next sync point, where it reads its inbox, in posting order.
    ``post(at_us, function, *args)`` runs it at IUT time ``at_us`` instead;
    requests for the same time run in posting order. ``at_us`` must not
    precede the read (``RemoteUpperTester.next_sync_us``).
    """

    def __init__(self, worker):
        self.worker = worker
        self.pending = []
        self.order = itertools.count()

    def post(self, at_us: int | None, function, *args) -> None:
        if at_us is None:
            self.worker.post(function, *args)
        else:
            self.worker.post(self._queue, at_us, next(self.order), function, args)

    def _queue(self, at_us, order, function, args) -> None:
        loop = asyncio.get_running_loop()
        assert loop.now_us <= at_us, ('the IUT took a request late', loop.now_us, at_us)
        heapq.heappush(self.pending, (at_us, order, function, args))
        loop.call_at(at_us / 1_000_000, self._drain)

    def _drain(self) -> None:
        now = asyncio.get_running_loop().now_us
        while self.pending and self.pending[0][0] <= now:
            _, _, function, args = heapq.heappop(self.pending)
            function(*args)


async def send_packets(ut: UpperTester, *packets) -> None:
    """The Upper Tester steps that send ``packets`` as they are."""
    ut.send(*packets)
