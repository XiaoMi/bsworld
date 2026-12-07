# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Upper Tester as tests see it.

``DirectUpperTester`` drives an IUT in the test's thread, for tests without
air; ``RemoteUpperTester`` has the in-thread runner (upper_tester.py) perform
HCI steps at the IUT's next sync point or at set IUT times, for tests with
air. It waits through the Lower Tester's ``serve``, which it gets, and knows
nothing else of it.
"""

import asyncio
from abc import ABC, abstractmethod
from functools import partial

from bscontroller import hci
from tests.qualification.hci_commands import set_event_masks
from tests.qualification.hci_rules import (
    CONNECTION_COMPLETE,
    HCI_REPLY_TIMEOUT_US,
    is_reply,
    matcher,
    reply_parameters,
)
from tests.qualification.upper_tester import UpperTester, UtRun, send_packets
from tests.support import LE_EVENT_MASK_V1

ErrorCode = hci.HCI_ErrorCode


def check_wait_budget(within_us):
    if within_us is not None and (type(within_us) is not int or within_us < 0):
        raise ValueError('within_us must be a non-negative integer or None')


class UpperTesterBase(ABC):
    """The Upper Tester, as the test sees it: the HCI events the IUT
    reported, and the commands the Upper Tester sends it.

    ``events`` holds the IUT's events the test has not taken yet, each with
    ``arrival``, its place in arrival order. The test reads it and takes
    from it through ``take()``, ``take_all()``, ``take_before()`` and
    ``event()``.
    """

    def __init__(self, output):
        self.events = []
        self.output = output
        # The reply to the command the test checked last, as received: typed
        # error decoders may keep Status only, although Core 4.5.1 still
        # requires an echoed handle.
        self.last_command_event = None

    def take_before(self, reply, predicate):
        """Take every event that matches ``predicate`` and came before ``reply``.

        Such as the IUT's reports of the events the Lower Tester kept up while
        it waited for the reply.
        """
        return self.take_all(
            lambda event: event.arrival < reply.arrival and predicate(event)
        )

    def take(self, match):
        """Take the first HCI event that matches, if any, without waiting.

        ``match`` is a predicate, an event type or a tuple of them.
        """
        predicate = matcher(match)
        for index, event in enumerate(self.events):
            if predicate(event):
                return self.events.pop(index)
        return None

    def take_all(self, match):
        """Take every HCI event that matches, in arrival order."""
        predicate = matcher(match)
        taken = [event for event in self.events if predicate(event)]
        self.events = [event for event in self.events if not predicate(event)]
        return taken

    def seen(self, match):
        """The first HCI event that matches, if any, left for the test to take."""
        predicate = matcher(match)
        return next((event for event in self.events if predicate(event)), None)

    def reported(self, match):
        """A condition for ``serve()``: the IUT reported an event that
        matches; its value is that event, taken."""
        return lambda: self.take(match)

    async def event(self, match, *, within_us=HCI_REPLY_TIMEOUT_US, serving=()):
        """Take the first event that matches; wait for it up to ``within_us``,
        serving the Lower Tester roles ``serving`` names meanwhile.

        ``match`` is a predicate, an event type or a tuple of them; the LE
        Connection Complete type also matches the Enhanced one, which the
        IUT reports instead as the event mask selects.
        """
        check_wait_budget(within_us)
        if match is hci.HCI_LE_Connection_Complete_Event:
            match = CONNECTION_COMPLETE
        return await self._wait(matcher(match), within_us, serving)

    @abstractmethod
    async def _wait(self, predicate, within_us, serving):
        """Take the first event that matches ``predicate`` within the budget."""

    @abstractmethod
    async def command(
        self,
        command,
        status=ErrorCode.SUCCESS,
        *,
        within_us=HCI_REPLY_TIMEOUT_US,
        serving=(),
    ):
        """Send a command and check its reply within the requested budget."""

    @abstractmethod
    async def run(
        self,
        steps,
        *args,
        within_us=HCI_REPLY_TIMEOUT_US,
        serving=(),
        **kwargs,
    ):
        """Run the Upper Tester steps ``steps(ut, *args, **kwargs)`` as one
        script and return their result within the budget."""

    async def masks(self, *, general=(1 << 64) - 1, le=LE_EVENT_MASK_V1, **options):
        await self.run(set_event_masks, general=general, le=le, **options)

    def _trace(self, direction, packet):
        """Write an HCI packet, ``TX`` to the IUT or ``RX`` from it, to the
        protocol log."""
        if self.output is not None:
            self.output.write(f'HCI {direction} {packet.hex()}\n')
            self.output.flush()


class DirectUpperTester(UpperTesterBase):
    """The Upper Tester of an HCI-only test: the IUT, ``controller``, runs in
    the test's thread and takes each packet at once. Waits use the test
    loop's clock."""

    def __init__(self, output, controller):
        super().__init__(output)
        self.changed = asyncio.Event()
        self.arrivals = 0
        self.controller = controller
        controller.set_packet_sink(self)

    def send(self, packet):
        self._trace('TX', packet)
        self.controller.on_packet(packet)

    def on_packet(self, packet):
        self._trace('RX', packet)
        event = hci.HCI_Packet.from_bytes(packet)
        event.arrival = self.arrivals
        self.arrivals += 1
        self.events.append(event)
        self.changed.set()

    async def _wait(self, predicate, within_us, serving):
        """Wait on the test loop's wall clock, measured in microseconds."""
        if serving:
            raise ValueError('a direct HCI test has no Lower Tester roles to serve')
        if (event := self.take(predicate)) is not None:
            return event
        if within_us == 0:
            raise AssertionError('no matching HCI event within 0 us')
        seconds = None if within_us is None else within_us / 1_000_000
        try:
            async with asyncio.timeout(seconds):
                while True:
                    self.changed.clear()
                    await self.changed.wait()
                    if (event := self.take(predicate)) is not None:
                        return event
        except TimeoutError:
            raise AssertionError(
                f'no matching HCI event within {within_us} us'
            ) from None

    async def command(
        self,
        command,
        status=ErrorCode.SUCCESS,
        *,
        within_us=HCI_REPLY_TIMEOUT_US,
        serving=(),
    ):
        if serving:
            raise ValueError('a direct HCI test has no Lower Tester roles to serve')
        check_wait_budget(within_us)
        self.send(bytes(command))
        event = await self.event(
            lambda event: is_reply(event, command), within_us=within_us
        )
        self.last_command_event = event
        return reply_parameters(command, event, status)

    async def run(
        self,
        steps,
        *args,
        within_us=HCI_REPLY_TIMEOUT_US,
        serving=(),
        **kwargs,
    ):
        """Run the steps here, with this Upper Tester as their ``ut``."""
        if serving:
            raise ValueError('a direct HCI test has no Lower Tester roles to serve')
        check_wait_budget(within_us)
        async with asyncio.timeout(None if within_us is None else within_us / 1e6):
            return await steps(self, *args, **kwargs)


class HciTester:
    """A test without air: only the Upper Tester, ``ut``, at ``controller``."""

    def __init__(self, output, controller):
        self.output = output
        self.ut = DirectUpperTester(output, controller)


class RemoteUpperTester(UpperTesterBase):
    """The Upper Tester at the IUT's HCI, as a test with air sees it.

    The test and the IUT exchange messages at the IUT's sync points, each
    multiple of ``sync_us`` of simulation time: there the IUT reads what the
    test sent before, and the test sees what the IUT reported up to then.
    ``perform(steps, ...)`` has the runner perform predefined HCI steps (see
    upper_tester.py) at the next sync point, ``next_sync_us``, or at the IUT
    time ``at_us=`` sets, no earlier. ``command()``, ``issue()`` and ``send()`` are the
    steps of one command or packet; ``finish()`` waits for a run's result.

    It waits through ``serve(*roles, until, within_us, name)``, the Lower
    Tester's, which serves the roles ``serving`` names meanwhile; ``clock()``
    is the tester's simulation time. Each HCI event of the IUT also goes to
    ``on_event``.
    """

    def __init__(self, output, *, serve, clock, on_event):
        super().__init__(output)
        self._serve = serve
        self._clock = clock
        self._on_event = on_event
        # The Upper Tester's runner at the IUT's HCI, the inbox that reaches
        # it, and the interval of the IUT's sync points, once attached.
        self.runner = self.inbox = self.sync_us = None
        self.runs = []

    def attach(self, runner, inbox, sync_us):
        """Reach the IUT through ``inbox``, which ``runner`` reads at each
        multiple of ``sync_us`` of IUT time."""
        self.runner, self.inbox, self.sync_us = runner, inbox, sync_us

    @property
    def next_sync_us(self):
        """The IUT's next sync point: where it reads what the test sends now,
        so a request without ``at_us`` starts there and ``at_us`` can be no
        earlier, and where the test sees what the IUT reported up to then."""
        return (self._clock() // self.sync_us + 1) * self.sync_us

    def perform(self, steps, *args, at_us=None, name=None, check=None, **kwargs):
        """Have the Upper Tester perform ``steps(ut, *args, **kwargs)`` at the
        IUT's next sync point, or at IUT time ``at_us``.

        Returns the ``UtRun`` at once: the test goes on meanwhile.
        ``finish()`` waits for its result.
        """
        if at_us is not None:
            assert at_us >= self.next_sync_us, (
                'the Upper Tester cannot run steps in time'
            )
        run = UtRun(name or steps.__name__, at_us, check)
        self.runs.append(run)
        if kwargs:
            steps = partial(steps, **kwargs)
        self.inbox.post(at_us, self.runner.start, run, steps, args)
        return run

    async def run(
        self,
        steps,
        *args,
        within_us=HCI_REPLY_TIMEOUT_US,
        serving=(),
        **kwargs,
    ):
        """Perform the steps at the next sync point and finish them, serving
        the roles ``serving`` names meanwhile."""
        return await self.finish(
            self.perform(steps, *args, **kwargs), within_us=within_us, serving=serving
        )

    async def running(self, run, *, serving=()):
        """Wait until ``run`` has started and return it.

        An RF event spanning its start can finish before the caller resumes.
        The run's reply budget is applied by ``finish()``.
        """
        await self._serve(
            *serving,
            until=lambda: run.start_us is not None or run.done(),
            within_us=None,
        )
        return run

    async def finish(self, run, *, within_us=HCI_REPLY_TIMEOUT_US, serving=()):
        """Wait for ``run`` to end within the budget and check its result.

        The budget starts at the later of now and the run's set start; a run
        counts by the IUT time it ended at. Meanwhile the Lower Tester serves
        the roles ``serving`` names.
        """
        check_wait_budget(within_us)
        if within_us is not None and run.at_us is not None:
            within_us += max(0, run.at_us - self._clock())
        await self._serve(
            *serving,
            until=lambda: run.done() and run,
            within_us=within_us,
            name=f'Upper Tester run {run.name}',
        )
        return run.result()

    async def stop(self, run, *, serving=()):
        """Stop ``run`` at the next IUT time a request can reach it, not
        before it starts, serving ``serving`` meanwhile."""
        if not run.done():
            # Not before it starts: a run set for later than a request can
            # reach is stopped at its time.
            later = (
                run.start_us is None
                and run.at_us is not None
                and run.at_us >= self.next_sync_us
            )
            self.inbox.post(run.at_us if later else None, self.runner.stop, run)
            await self._serve(*serving, until=run.done, within_us=None)
        if not run.future.cancelled():
            run.result()
        run.checked = True

    def issue(self, command, status=ErrorCode.SUCCESS, *, at_us=None):
        """Have the Upper Tester send ``command``, at ``at_us`` if set;
        return the ``UtRun``.

        Finishing it checks the reply's status and gives its parameters.
        """

        def check(event):
            self.last_command_event = run.replies[-1]
            return reply_parameters(command, event, status)

        run = self.perform(
            UpperTester.request, command, at_us=at_us, name=command.name, check=check
        )
        return run

    async def command(
        self,
        command,
        status=ErrorCode.SUCCESS,
        *,
        within_us=HCI_REPLY_TIMEOUT_US,
        serving=(),
    ):
        """Have the Upper Tester send ``command``; wait for and check its
        reply, serving the roles ``serving`` names meanwhile."""
        check_wait_budget(within_us)
        return await self.finish(
            self.issue(command, status), within_us=within_us, serving=serving
        )

    def send(self, packet, *, at_us=None):
        """Have the Upper Tester send ``packet`` as it is, at ``at_us`` if
        set; return the ``UtRun``."""
        return self.perform(send_packets, packet, at_us=at_us, name='send')

    async def _wait(self, predicate, within_us, serving):
        """Wait on the Lower Tester's simulation clock, serving its RF roles."""
        return await self._serve(
            *serving, until=self.reported(predicate), within_us=within_us
        )

    def on_packet(self, packet, arrival, time_us, run=None):
        """Take the ``arrival``-th packet of the Controller, sent at IUT time
        ``time_us``; ``run`` names the run whose command it replies to."""
        self._trace('RX', packet)
        event = hci.HCI_Packet.from_bytes(packet)
        event.arrival, event.time_us = arrival, time_us
        self._on_event(event)
        if run is not None:
            run.replies.append(event)
        else:
            self.events.append(event)

    def claim(self, arrival):
        """A run took the ``arrival``-th packet: it is the run's to check, so
        ``events`` no longer holds it."""
        self.events = [event for event in self.events if event.arrival != arrival]

    def note_sent(self, run, packets):
        """Record, on the tester's loop, what ``run`` sent."""
        for packet in packets:
            self._trace('TX', packet)
        run.sent.extend(packets)

    def check_runs(self, *, ended=False):
        """Raise the error of a run that ended without being finished.

        With ``ended``, at the end of a test that passed, each run must also
        have ended, or the test stopped it: else its checks never ran.
        """
        for run in self.runs:
            if run.checked:
                continue
            if run.done() and not run.future.cancelled():
                run.result()
            elif ended:
                raise AssertionError(f'Upper Tester run {run.name} did not end')
