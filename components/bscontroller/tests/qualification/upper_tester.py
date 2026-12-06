# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Upper Tester's runner at the IUT's HCI, in the IUT's thread.

It performs predefined HCI steps, ``async def steps(ut, *args)``, on the
IUT's loop and simulation time, from the IUT time the test sets
(``RemoteUpperTester.perform`` in hci_tester.py). Steps use only their
arguments and ``ut``, an ``UpperTester``, and return their result to the
test. Every packet of the Controller also reaches the test. PROTOCOL.md
explains the design.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import heapq
import itertools
from collections import defaultdict, deque
from collections.abc import Callable

from bscontroller import hci
from bscontroller.linklayer import LL_RESPONSE_TIMEOUT_US

ErrorCode = hci.HCI_ErrorCode
REPLIES = (hci.HCI_Command_Complete_Event, hci.HCI_Command_Status_Event)
# How long a wait for an HCI packet lasts by default: one second.
HCI_REPLY_TIMEOUT_US = 1_000_000
# An LL procedure ends within the LL response timeout (Core Vol 6, Part B,
# 5.2): Upper Tester steps wait that long for the event that reports its end.
PROCEDURE_TIMEOUT_US = LL_RESPONSE_TIMEOUT_US


# The Controller reports a connection with either event, as the Host's
# event mask selects.
CONNECTION_COMPLETE = (
    hci.HCI_LE_Connection_Complete_Event,
    hci.HCI_LE_Enhanced_Connection_Complete_Event,
)


def matcher(match) -> Callable:
    """A predicate on HCI packets; ``match`` is one already, or a packet
    type, or a tuple of them."""
    if isinstance(match, type | tuple):
        return lambda packet: isinstance(packet, match)
    return match


def is_reply(event, command):
    """Whether ``event`` is the Command Complete or Status of ``command``."""
    return isinstance(event, REPLIES) and event.command_opcode == command.op_code


def reply_parameters(command, event, status=ErrorCode.SUCCESS):
    """Check the reply ``event`` to ``command``; return its parameters.

    ``status`` is the status, or a tuple of the statuses, it may have.
    """
    expected = (
        hci.HCI_Command_Status_Event
        if isinstance(command, hci.HCI_AsyncCommand)
        else hci.HCI_Command_Complete_Event
    )
    assert isinstance(event, expected), (command.name, event)
    assert event.num_hci_command_packets == 1
    parameters = (
        event
        if isinstance(event, hci.HCI_Command_Status_Event)
        else event.return_parameters
    )
    actual = (
        parameters.data[0]
        if isinstance(parameters, hci.HCI_GenericReturnParameters)
        else parameters[0]
        if isinstance(parameters, bytes)
        else parameters.status
    )
    allowed = status if isinstance(status, tuple) else (status,)
    assert actual in allowed, (command.name, actual, status)
    return parameters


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

    async def command(self, command, status=ErrorCode.SUCCESS):
        """Send ``command``; check its reply's status; return its parameters.

        ``status`` is the status, or a tuple of the statuses, it may have.
        """
        event = await command_reply(self, command)
        return reply_parameters(command, event, status)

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

    async def event(self, match, *, timeout_us=HCI_REPLY_TIMEOUT_US, claim=True):
        """Take the first packet that matches; wait for it up to ``timeout_us``."""
        packet = await self.event_until(match, self.now_us + timeout_us, claim=claim)
        assert packet is not None, (
            f'{self.run.name}: no matching HCI packet within {timeout_us} us'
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

    Awaiting it, through ``RemoteUpperTester.finish()``, gives its result or
    raises what it raised. ``sent`` and ``replies`` hold, on the tester's
    loop, the packets it sent and the replies to its commands, in order.
    """

    def __init__(self, name: str, at_us: int, check=None):
        self.name = name
        self.at_us = at_us
        # Applied to the steps' result on the tester's loop.
        self.check = check
        self.checked = False
        self.future = concurrent.futures.Future()
        self.sent = []
        self.replies = []
        # The task on the IUT's loop, once the run started.
        self.task = None
        # Whether the test stopped it, also before it started.
        self.stopped = False
        # The IUT time it ended at, once it ended.
        self.end_us = None

    def done(self) -> bool:
        return self.future.done()

    def result(self):
        """The steps' result, checked; raises what they raised."""
        self.checked = True
        result = self.future.result()
        return result if self.check is None else self.check(result)

    def _finished(self, task: asyncio.Task) -> None:
        # Runs on the IUT's loop: its time is the run's end.
        self.end_us = asyncio.get_running_loop().now_us
        if task.cancelled():
            self.future.cancel()
        elif (error := task.exception()) is not None:
            self.future.set_exception(error)
        else:
            self.future.set_result(task.result())

    def __repr__(self):
        return f'<UtRun {self.name} at {self.at_us} us>'


class UtRunner:
    """The Upper Tester at the IUT's HCI, in the IUT's thread: it performs
    the tests' steps.

    Each packet of the Controller goes to the test, through
    ``upper(packet, arrival, time_us, run)``, and to each active run; a
    reply to a run's command goes to that run only, and ``run`` names it.
    ``arrival`` numbers the packets in arrival order; ``time_us`` is the IUT
    time the Controller sent it at. The test learns what a run sent through
    ``note(run, packets)``, and which packet a run took first through
    ``claim(arrival)``.
    """

    def __init__(self, port, upper, note, claim):
        self.connection = port.attach(self)
        self.upper = upper
        self.note = note
        self._claim = claim
        self.active = []
        self.arrivals = 0
        self.claimed = set()
        self.awaiting = defaultdict(deque)

    def start(self, run: UtRun, steps, args) -> None:
        """Start ``steps(ut, *args)`` now, on the IUT's loop, unless the test
        stopped the run before."""
        if run.stopped:
            run.future.cancel()
            return
        ut = UpperTester(self, run)

        async def perform():
            self.active.append(ut)
            try:
                return await steps(ut, *args)
            finally:
                self.active.remove(ut)

        run.task = asyncio.get_running_loop().create_task(perform())
        run.task.add_done_callback(run._finished)

    def stop(self, run: UtRun) -> None:
        """Stop ``run``; one not started yet does not start."""
        run.stopped = True
        if run.task is not None:
            run.task.cancel()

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
        self.upper(packet, arrival, time_us, owner.run if owner is not None else None)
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
            self._claim(arrival)

    def send(self, ut: UpperTester, packets, *, claim_reply=False) -> None:
        packets = [bytes(packet) for packet in packets]
        self.note(ut.run, packets)
        # The Controller delivers each HCI packet in a callback of its own,
        # so the packets go in at once, as from a Host on the IUT.
        for packet in packets:
            if len(packet) >= 4 and packet[0] == hci.HCI_COMMAND_PACKET:
                opcode = int.from_bytes(packet[1:3], 'little')
                self.awaiting[opcode].append(ut if claim_reply else None)
            self.connection.on_packet(packet)


class UtInbox:
    """Hand the test's requests to the Upper Tester at set IUT times.

    ``post(at_us, function, *args)`` runs ``function(*args)`` on the IUT's
    loop at ``at_us``; requests for the same time run in posting order. The
    IUT reads its inbox once per step at least, so ``at_us`` must lie at
    least a step ahead.
    """

    def __init__(self, worker):
        self.worker = worker
        self.pending = []
        self.order = itertools.count()

    def post(self, at_us: int, function, *args) -> None:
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


async def command_reply(ut: UpperTester, command):
    """The Upper Tester steps of one command: send it, return its reply."""
    ut._runner.send(ut, (command,), claim_reply=True)
    return await ut.event(lambda event: is_reply(event, command))


async def send(ut: UpperTester, *packets) -> None:
    """The Upper Tester steps that send ``packets`` as they are."""
    ut.send(*packets)
