# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Upper Tester as tests see it, and HCI command builders.

``DirectUpperTester`` drives an IUT in the test's thread, for tests without
air; ``RemoteUpperTester`` has the in-thread runner (upper_tester.py) perform
HCI steps at set IUT times, for tests with air.
"""

import asyncio
import os
from abc import ABC, abstractmethod

from bscontroller import DEFAULT_INBOX_POLL_US, hci
from bscontroller.hci import (
    HCI_LE_ADV_INTERVAL_MIN,
    HCI_LE_EXT_ADV_DATA_FRAGMENT_SIZE_MAX,
    HCI_LE_PERIODIC_SYNC_TIMEOUT_MIN,
)
from bscontroller.radio.base import (
    Phy,
)
from tests.qualification.packets import PEER_ADDRESS
from tests.qualification.upper_tester import (
    CONNECTION_COMPLETE,
    HCI_REPLY_TIMEOUT_US,
    UtRun,
    command_reply,
    is_reply,
    matcher,
    reply_parameters,
)
from tests.qualification.upper_tester import send as send_packets
from tests.support import LE_EVENT_MASK_V1

AdvType = hci.HCI_LE_Set_Advertising_Parameters_Command.AdvertisingType


TX_POWER_NO_PREFERENCE = (
    hci.HCI_LE_Set_Extended_Advertising_Parameters_Command.TX_POWER_NO_PREFERENCE
)


ErrorCode = hci.HCI_ErrorCode


# The IUT reads the tester's messages once per step of simulation time, by
# default the Controller's own (100 ms); BSIM_IUT_STEP_US selects another, in
# microseconds. The step does not change what the IUT does: each message names
# the IUT time to act at.
IUT_STEP_US = int(os.environ.get('BSIM_IUT_STEP_US', DEFAULT_INBOX_POLL_US))


# Upper Tester steps the test asks for run this long later at the earliest:
# the IUT must have read the request by then. It bounds IUT_STEP_US;
# BSIM_IUT_HANDOFF_US selects another, in microseconds.
IUT_HANDOFF_US = int(os.environ.get('BSIM_IUT_HANDOFF_US', '128000'))


# While it waits for the IUT, the tester looks for the IUT's HCI this often.
UT_POLL_US = 1_000


def check_wait_budget(within_us):
    if within_us is not None and (type(within_us) is not int or within_us < 0):
        raise ValueError('within_us must be a non-negative integer or None')


class UpperTesterBase(ABC):
    """The Upper Tester, as the test sees it: the HCI events the IUT
    reported, and the commands the Upper Tester sends it.

    ``events`` holds the IUT's events the test has not taken yet, each with
    ``arrival``, its place in arrival order.
    """

    def __init__(self, output=None):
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
        taken = []
        while (
            event := self.take(
                lambda event: event.arrival < reply.arrival and predicate(event)
            )
        ) is not None:
            taken.append(event)
        return taken

    def take(self, match):
        """Take the first HCI event that matches, if any, without waiting.

        ``match`` is a predicate, an event type or a tuple of them.
        """
        predicate = matcher(match)
        for index, event in enumerate(self.events):
            if predicate(event):
                return self.events.pop(index)
        return None

    def reported(self, match):
        """A condition for ``serve()``: the IUT reported an event that
        matches; its value is that event, taken."""
        return lambda: self.take(match)

    @abstractmethod
    async def expect(self, predicate, *, within_us=HCI_REPLY_TIMEOUT_US, serving=()):
        """Take the first matching event within the requested clock budget."""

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

    async def event(self, event_type, **options):
        if event_type == hci.HCI_LE_Connection_Complete_Event:
            event_type = CONNECTION_COMPLETE
        return await self.expect(event_type, **options)

    async def masks(self, *, general=(1 << 64) - 1, le=LE_EVENT_MASK_V1, **options):
        await self.command(
            hci.HCI_Set_Event_Mask_Command(general.to_bytes(8, 'little')), **options
        )
        await self.command(
            hci.HCI_LE_Set_Event_Mask_Command(le.to_bytes(8, 'little')), **options
        )


class DirectUpperTester(UpperTesterBase):
    """The Upper Tester of an HCI-only test: the IUT, ``input``, runs in the
    test's thread and takes each packet at once. Waits use the test loop's
    clock."""

    def __init__(self, output=None):
        super().__init__(output)
        self.changed = asyncio.Event()
        self.input = None
        self.arrivals = 0

    def send(self, packet):
        if self.output is not None:
            self.output.write(f'HCI TX {packet.hex()}\n')
            self.output.flush()
        self.input.on_packet(packet)

    def on_packet(self, packet):
        if self.output is not None:
            self.output.write(f'HCI RX {packet.hex()}\n')
            self.output.flush()
        event = hci.HCI_Packet.from_bytes(packet)
        event.arrival = self.arrivals
        self.arrivals += 1
        self.events.append(event)
        self.changed.set()

    async def expect(self, predicate, *, within_us=HCI_REPLY_TIMEOUT_US, serving=()):
        """Wait on the test loop's wall clock, measured in microseconds."""
        check_wait_budget(within_us)
        if serving:
            raise ValueError('a direct HCI test has no Lower Tester roles to serve')
        seconds = None if within_us is None else within_us / 1_000_000
        if (event := self.take(predicate)) is not None:
            return event
        if within_us == 0:
            raise AssertionError('no matching HCI event within 0 us')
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
        event = await self.expect(
            lambda event: is_reply(event, command), within_us=within_us
        )
        self.last_command_event = event
        return reply_parameters(command, event, status)


class HciTester:
    """A test without air: only the Upper Tester, ``ut``."""

    def __init__(self, output=None):
        self.output = output
        self.ut = DirectUpperTester(output)


class RemoteUpperTester(UpperTesterBase):
    """The Upper Tester at the IUT's HCI, as a test with air sees it.

    ``perform(steps, ..., at_us=)`` has the runner perform predefined HCI
    steps (see upper_tester.py) at a set IUT time, ``handoff_us`` at the
    earliest. ``command()``, ``issue()`` and ``send()`` are the steps of one
    command or packet; ``finish()`` waits for a run's result. While the test
    waits, the Lower Tester ``lt`` serves the roles ``serving`` names.
    """

    def __init__(self, lt, output):
        super().__init__(output)
        self.lt = lt
        # The Upper Tester's runner at the IUT's HCI, and the inbox that
        # reaches it, once attached.
        self.runner = self.inbox = None
        self.runs = []

    @property
    def handoff_us(self):
        """The earliest IUT time at which steps the test asks for now run."""
        return self.lt.radio.now_us + IUT_HANDOFF_US

    def perform(self, steps, *args, at_us=None, name=None, check=None):
        """Have the Upper Tester perform ``steps(ut, *args)`` at IUT time
        ``at_us``.

        ``at_us`` defaults to ``handoff_us``, the earliest. Returns the
        ``UtRun`` at once: the test goes on meanwhile. ``finish()`` waits for
        its result.
        """
        at_us = self.handoff_us if at_us is None else at_us
        assert at_us >= self.handoff_us, 'the Upper Tester cannot run steps in time'
        run = UtRun(name or steps.__name__, at_us, check)
        self.runs.append(run)
        self.inbox.post(at_us, self.runner.start, run, steps, args)
        return run

    async def running(self, run, *, serving=()):
        """Reach the run's scheduled time and return it.

        An RF event spanning that time can finish before the caller resumes.
        The run's reply budget is applied by ``finish()``.
        """
        await self.lt.serve(
            *serving,
            until=self.lt.reached(run.at_us),
            within_us=None,
        )
        return run

    async def finish(self, run, *, within_us=HCI_REPLY_TIMEOUT_US, serving=()):
        """Wait for ``run`` to end within the budget and check its result.

        The budget starts at the later of now and the run's scheduled start.

        Meanwhile the Lower Tester serves the roles ``serving`` names.
        """
        return await self.lt.serve(*serving, until=run, within_us=within_us)

    async def stop(self, run, *, serving=()):
        """Stop ``run`` at the next IUT time a request can reach it, not
        before it starts, serving ``serving`` meanwhile."""
        if not run.done():
            at_us = max(self.handoff_us, run.at_us)
            self.inbox.post(at_us, self.runner.stop, run)
            await self.lt.serve(*serving, until=run.done, within_us=None)
        if not run.future.cancelled():
            run.result()
        run.checked = True

    def issue(self, command, status=ErrorCode.SUCCESS, *, at_us=None):
        """Have the Upper Tester send ``command`` at ``at_us``; return the
        ``UtRun``.

        Finishing it checks the reply's status and gives its parameters.
        """

        def check(event):
            self.last_command_event = run.replies[-1]
            return reply_parameters(command, event, status)

        run = self.perform(
            command_reply, command, at_us=at_us, name=command.name, check=check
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
        """Have the Upper Tester send ``command`` now; wait for and check its
        reply, serving the roles ``serving`` names meanwhile."""
        check_wait_budget(within_us)
        return await self.finish(
            self.issue(command, status), within_us=within_us, serving=serving
        )

    def send(self, packet):
        """Have the Upper Tester send ``packet`` as it is, at ``handoff_us``;
        return the ``UtRun``."""
        return self.perform(send_packets, packet, name='send')

    async def expect(self, predicate, *, within_us=HCI_REPLY_TIMEOUT_US, serving=()):
        """Wait on the Lower Tester's simulation clock, serving its RF roles."""
        return await self.lt.serve(
            *serving, until=self.reported(predicate), within_us=within_us
        )

    def on_packet(self, packet, arrival, time_us, run=None):
        """Take the ``arrival``-th packet of the Controller, sent at IUT time
        ``time_us``; ``run`` names the run whose command it replies to."""
        self.output.write(f'HCI RX {packet.hex()}\n')
        self.output.flush()
        event = hci.HCI_Packet.from_bytes(packet)
        event.arrival, event.time_us = arrival, time_us
        if (
            isinstance(event, hci.HCI_Command_Complete_Event)
            and is_reply(event, hci.HCI_Reset_Command())
            and getattr(event.return_parameters, 'status', None) == ErrorCode.SUCCESS
        ):
            # The IUT has reset: every connection, CIS, train and BIG ended.
            self.lt.end_roles()
        if run is not None:
            run.replies.append(event)
            return
        self.events.append(event)
        if isinstance(event, hci.HCI_Disconnection_Complete_Event):
            # The IUT closed it: the connection, or a CIS or session on it.
            self.lt.end_roles(event.connection_handle)

    def claim(self, arrival):
        """A run took the ``arrival``-th packet: it is the run's to check, so
        ``events`` no longer holds it."""
        self.events = [event for event in self.events if event.arrival != arrival]

    def note_sent(self, run, packets):
        """Record, on the tester's loop, what ``run`` sent."""
        for packet in packets:
            self.output.write(f'HCI TX {packet.hex()}\n')
        self.output.flush()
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


def legacy_parameters(**changes):
    values = {
        'advertising_interval_min': HCI_LE_ADV_INTERVAL_MIN,
        'advertising_interval_max': HCI_LE_ADV_INTERVAL_MIN,
        'advertising_type': AdvType.ADV_IND,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'peer_address_type': hci.AddressType.PUBLIC_DEVICE,
        'peer_address': hci.Address.ANY,
        'advertising_channel_map': 1,
        'advertising_filter_policy': 0,
    }
    return hci.HCI_LE_Set_Advertising_Parameters_Command(**(values | changes))


def extended_parameters(*, coding_options=None, **changes):
    values = {
        'advertising_handle': 0,
        'advertising_event_properties': 0,
        'primary_advertising_interval_min': HCI_LE_ADV_INTERVAL_MIN,
        'primary_advertising_interval_max': HCI_LE_ADV_INTERVAL_MIN,
        'primary_advertising_channel_map': 1,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'peer_address_type': hci.AddressType.PUBLIC_DEVICE,
        'peer_address': hci.Address.ANY,
        'advertising_filter_policy': 0,
        'advertising_tx_power': TX_POWER_NO_PREFERENCE,
        'primary_advertising_phy': Phy.LE_1M,
        'secondary_advertising_max_skip': 0,
        'secondary_advertising_phy': Phy.LE_1M,
        'advertising_sid': 3,
        'scan_request_notification_enable': 0,
    }
    if coding_options is None:
        return hci.HCI_LE_Set_Extended_Advertising_Parameters_Command(
            **(values | changes)
        )
    return hci.HCI_LE_Set_Extended_Advertising_Parameters_V2_Command(
        **(values | changes),
        primary_advertising_phy_options=coding_options[0],
        secondary_advertising_phy_options=coding_options[1],
    )


def scan_parameters(*, extended=False, **changes):
    if extended:
        values = {
            'own_address_type': hci.OwnAddressType.PUBLIC,
            'scanning_filter_policy': 0,
            'scanning_phys': hci.PhyBit.LE_1M,
            'scan_types': [0],
            'scan_intervals': [48],
            'scan_windows': [48],
        }
        return hci.HCI_LE_Set_Extended_Scan_Parameters_Command(**(values | changes))
    values = {
        'le_scan_type': 0,
        'le_scan_interval': 48,
        'le_scan_window': 48,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'scanning_filter_policy': 0,
    }
    return hci.HCI_LE_Set_Scan_Parameters_Command(**(values | changes))


def create_connection(*, extended=False, **changes):
    values = {
        'initiator_filter_policy': 0,
        'own_address_type': hci.OwnAddressType.PUBLIC,
        'peer_address_type': hci.AddressType.RANDOM_DEVICE,
        'peer_address': PEER_ADDRESS,
    }
    if extended:
        values |= {
            'initiating_phys': hci.PhyBit.LE_1M,
            'scan_intervals': [48],
            'scan_windows': [48],
            'connection_interval_mins': [24],
            'connection_interval_maxs': [24],
            'max_latencies': [0],
            'supervision_timeouts': [100],
            'min_ce_lengths': [0],
            'max_ce_lengths': [0],
        }
        return hci.HCI_LE_Extended_Create_Connection_Command(**(values | changes))
    values |= {
        'le_scan_interval': 48,
        'le_scan_window': 48,
        'connection_interval_min': 24,
        'connection_interval_max': 24,
        'max_latency': 0,
        'supervision_timeout': 100,
        'min_ce_length': 0,
        'max_ce_length': 0,
    }
    return hci.HCI_LE_Create_Connection_Command(**(values | changes))


def create_sync(**changes):
    values = {
        'options': 0,
        'advertising_sid': 3,
        'advertiser_address_type': hci.AddressType.RANDOM_DEVICE,
        'advertiser_address': PEER_ADDRESS,
        'skip': 0,
        'sync_timeout': HCI_LE_PERIODIC_SYNC_TIMEOUT_MIN,
        'sync_cte_type': 0,
    }
    return hci.HCI_LE_Periodic_Advertising_Create_Sync_Command(**(values | changes))


def extended_enable(enable=1, handle=0):
    return hci.HCI_LE_Set_Extended_Advertising_Enable_Command(
        enable, [handle], [0], [0]
    )


async def le_features(tester):
    """Return the IUT's LE features page 0 as an integer mask."""
    result = await tester.ut.command(hci.HCI_LE_Read_Local_Supported_Features_Command())
    return int.from_bytes(result.le_features, 'little')


async def set_extended_data(tester, data, *, response=False, preference=0, handle=0):
    command = (
        hci.HCI_LE_Set_Extended_Scan_Response_Data_Command
        if response
        else hci.HCI_LE_Set_Extended_Advertising_Data_Command
    )
    operation = hci.HCI_LE_Set_Extended_Advertising_Data_Command.Operation
    limit = HCI_LE_EXT_ADV_DATA_FRAGMENT_SIZE_MAX
    if len(data) <= limit:
        await tester.ut.command(
            command(handle, operation.COMPLETE_DATA, preference, data)
        )
        return
    for offset in range(0, len(data), limit):
        fragment = (
            operation.FIRST_FRAGMENT
            if offset == 0
            else (
                operation.LAST_FRAGMENT
                if offset + limit >= len(data)
                else operation.INTERMEDIATE_FRAGMENT
            )
        )
        await tester.ut.command(
            command(handle, fragment, preference, data[offset : offset + limit])
        )
