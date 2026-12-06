# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Advertising set lifetime, train scheduling and radio reservations."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import fields, replace
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING

from bscontroller.address import OwnAddressType
from bscontroller.errors import ErrorCode
from bscontroller.linklayer import (
    LEGACY_ADVERTISING_HANDLE,
    LL_ADV_DELAY_MAX_US,
    LL_ADV_PRIMARY_CHANNELS,
    LL_EVENT_COUNTER_MASK,
    LL_INSTANT_MIN_LISTENING_EVENTS,
    LL_MAFS_US,
    LL_PERIODIC_INTERVAL_UNIT_US,
    LL_SCA_50_PPM,
    PDU_ADV_ADI_DID_MASK,
    PDU_CRC_SIZE,
)
from bscontroller.linklayer.advertising_event import (
    advertising_event_time_us,
    advertising_time_us,
    periodic_time_us,
    subevent_pdu,
    subevent_time_us,
)
from bscontroller.linklayer.advertising_pdu import ExtendedPdu
from bscontroller.linklayer.advertising_radio import (
    advertise_extended,
    advertise_legacy,
    periodic_transmit,
    response_receive,
    subevent_transmit,
)
from bscontroller.linklayer.api import (
    AddressSnapshot,
    AdvertisingConfig,
    AdvertisingPayload,
)
from bscontroller.linklayer.channel_selection import channel_selection_2
from bscontroller.linklayer.discovery import Advertising
from bscontroller.linklayer.pawr import (
    PawrAdvertiser,
    SlotResponse,
    Subevent,
    SubeventData,
    SubeventResponses,
    fits,
    indication_limit_us,
)
from bscontroller.linklayer.resource import PendingOperation
from bscontroller.linklayer.scheduler import (
    RadioPriority,
    RadioReservation,
    first_radio_gap,
)
from bscontroller.linklayer.timing import (
    LL_INSTANT_PAST_THRESHOLD,
    connect_exchange_us,
    counter_distance,
    window_widening,
)
from bscontroller.radio.base import PHY_OCTET_BITS, RADIO_SWITCH_TIME_US, wait_until_us

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Container
    from contextlib import AbstractContextManager
    from random import Random

    from bscontroller.address import Address
    from bscontroller.linklayer.connection import Connection
    from bscontroller.linklayer.discovery import Initiating
    from bscontroller.linklayer.listener import AdvertisingListener
    from bscontroller.linklayer.pawr import PawrTiming
    from bscontroller.linklayer.privacy import Privacy
    from bscontroller.linklayer.resource import RadioResourceManager
    from bscontroller.linklayer.results import ConnectionAccepted
    from bscontroller.radio.base import Radio, Received

# A Channel Map Update Indication goes out in at least six events before its
# Instant; one more covers a PAwR event already under way (LL.TS 4.2.3.13).
LL_PERIODIC_CHANNEL_MAP_UPDATE_EVENTS = LL_INSTANT_MIN_LISTENING_EVENTS + 1


def periodic_transmit_start_us(item: Advertising) -> int:
    """Radio preparation start for the next AUX_SYNC_IND train."""
    return item.periodic_next_us - RADIO_SWITCH_TIME_US


def periodic_transmit_window(item: Advertising) -> RadioReservation:
    """Next AUX_SYNC_IND train, including AUX_CHAIN_IND fragments and T_MAFS.

    Reuse the train duration while its packet layout is unchanged.
    """
    return RadioReservation(
        periodic_transmit_start_us(item),
        periodic_time_us(item) + LL_MAFS_US + RADIO_SWITCH_TIME_US,
        item.periodic_interval * LL_PERIODIC_INTERVAL_UNIT_US,
        RadioPriority.PERIODIC_TX,
    )


def subevent_start_us(item: Advertising) -> int:
    """Start of the next AUX_SYNC_SUBEVENT_IND of an enabled PAwR train."""
    assert item.pawr is not None and item.pawr_state is not None
    return item.periodic_next_us + item.pawr.subevent_offset_us(
        item.pawr_state.subevent
    )


def subevent_transmit_window(item: Advertising, connecting: bool) -> RadioReservation:
    """Next AUX_SYNC_SUBEVENT_IND, or the AUX_CONNECT_REQ exchange replacing it.

    Later subevents recur every subevent interval; their data is not known yet.
    """
    timing, state = item.pawr, item.pawr_state
    assert timing is not None and state is not None
    entry = state.data.get(state.instance(timing.num_subevents))
    duration = (
        connect_exchange_us(
            item.secondary_phy, request_coding=item.secondary_coding.factor()
        )
        if connecting
        else subevent_time_us(item, entry.data if entry else b'')
    )
    return RadioReservation(
        subevent_start_us(item) - RADIO_SWITCH_TIME_US,
        duration + RADIO_SWITCH_TIME_US,
        timing.subevent_interval_us
        if timing.num_subevents > 1
        else item.periodic_interval * LL_PERIODIC_INTERVAL_UNIT_US,
        RadioPriority.PERIODIC_TX,
    )


def response_receive_window(
    item: Advertising, responses: SubeventResponses
) -> RadioReservation:
    """The remaining response slots the Host asked to listen to after one subevent."""
    timing = item.pawr
    assert timing is not None
    first = responses.slot_start_us(timing)
    last = responses.start_us + timing.slot_offset_us(responses.slots[-1])
    widening = window_widening(last - responses.start_us, LL_SCA_50_PPM)
    return RadioReservation(
        first - widening - RADIO_SWITCH_TIME_US,
        last
        - first
        + timing.response_slot_spacing_us
        + 2 * widening
        + RADIO_SWITCH_TIME_US,
        priority=RadioPriority.PERIODIC_RX,
    )


class AdvertisingManager:
    def __init__(
        self,
        radio: Radio,
        resource: RadioResourceManager,
        listener: AdvertisingListener,
        privacy: Privacy,
        *,
        random: Random,
        public_address: Callable[[], Address | None],
        accept_list: Container[Address],
        new_access_address: Callable[..., int],
        transmit: Callable[..., Awaitable[int | None]],
        receive_response: Callable[..., Awaitable[Received | None]],
        with_radiative_power: Callable[[ExtendedPdu], ExtendedPdu],
        trace: Callable[[str], None],
        pending_initiation: Callable[[Advertising, int], Initiating | None],
        connect: Callable[[Advertising, Initiating, int, int], Awaitable[None]],
        can_accept_connection: Callable[[Address], bool],
        accept_connection: Callable[[ConnectionAccepted], Connection | None],
        committing_connect_response: Callable[
            [ConnectionAccepted], AbstractContextManager[Callable[[], bool]]
        ],
        channel_map: Callable[[], int],
        big_info: Callable[[int, int], bytes],
    ):
        self.radio = radio
        self.resource = resource
        self.listener = listener
        self.privacy = privacy
        self.accept_list = accept_list
        self.transmit = transmit
        self.receive_response = receive_response
        self.with_radiative_power = with_radiative_power
        self.trace = trace
        self._random = random
        self._public_address = public_address
        self._new_access_address = new_access_address
        self._pending_initiation = pending_initiation
        self._connect = connect
        self.can_accept_connection = can_accept_connection
        self.accept_connection = accept_connection
        self.committing_connect_response = committing_connect_response
        self._channel_map = channel_map
        self._big_info = big_info
        self._contexts: dict[int, Advertising] = {}
        self.contexts = MappingProxyType(self._contexts)
        self._current_event: Advertising | None = None
        self._periodic_event = False

    def publish(self, item: Advertising) -> None:
        self._contexts[item.handle] = item

    def configure(self, candidate: Advertising) -> None:
        current = self._contexts.get(candidate.handle)
        if current is not None and (
            current.periodic_enabled or candidate.handle == LEGACY_ADVERTISING_HANDLE
        ):
            # A periodic exchange may still hold this context while the Host
            # configures the primary advertising set.
            for field in fields(AdvertisingConfig):
                setattr(current, field.name, getattr(candidate, field.name))
            current.identity_address = candidate.identity_address
            current.identity_target = candidate.identity_target
        else:
            if current is None and candidate.handle != LEGACY_ADVERTISING_HANDLE:
                candidate.did = self._random.randrange(PDU_ADV_ADI_DID_MASK + 1)
            self.publish(candidate)

    def set_decision_data(self, item: Advertising, flags: int, data: bytes) -> None:
        item.decision_flags, item.decision_data = flags, bytes(data)

    def set_random_address(self, item: Advertising, address: Address) -> None:
        address = AddressSnapshot(address)
        item.random_address = address
        if OwnAddressType(item.own_address_type).uses_random_fallback:
            item.identity_address = address
            # Keep the address already sent through the response to this event.
            if not item.enabled:
                item.address = address

    def store_data(
        self,
        item: Advertising,
        payload: AdvertisingPayload,
        data: bytes,
        *,
        renew: bool = False,
    ) -> None:
        setattr(item, payload.value, bytearray(data))
        if renew:
            self.renew_data_identity(item, payload)

    def renew_data_identity(
        self, item: Advertising, payload: AdvertisingPayload
    ) -> None:
        """Choose a different DID for the set or train (Vol 6, Part B, 4.4.2.11)."""
        value = self._random.randrange(PDU_ADV_ADI_DID_MASK)
        if payload is AdvertisingPayload.PERIODIC:
            item.periodic_did = value + (value >= item.periodic_did)
        else:
            item.did = value + (value >= item.did)

    def configure_periodic(
        self,
        item: Advertising,
        interval: int,
        maximum: int,
        pawr: PawrTiming | None,
        response_slots: int,
    ) -> None:
        if not item.periodic_interval:
            # The first periodic configuration seeds a random DID (4.4.2.11).
            item.periodic_did = self._random.randrange(PDU_ADV_ADI_DID_MASK + 1)
        item.periodic_interval = interval
        item.periodic_interval_max = maximum
        item.pawr = pawr
        item.pawr_response_slots = response_slots if pawr is not None else 0

    def store_subevent_data(
        self, item: Advertising, entries: list[tuple[int, SubeventData]]
    ) -> None:
        assert item.pawr_state is not None
        item.pawr_state.data.update(entries)

    def set_big_info(
        self, item: Advertising, info: bytes, interval: int | None = None
    ) -> None:
        if interval is not None:
            item.periodic_interval = interval
        item.big_info = info

    def remove(self, handle: int) -> None:
        if self._contexts.pop(handle) is self._current_event:
            self._current_event = None

    def clear(self) -> None:
        self._contexts.clear()
        self._current_event = None

    def current(self, item: Advertising) -> bool:
        """Whether ``item`` is still the set the Host knows by its handle.

        Work queued for a removed or replaced set never touches the new one.
        """
        return self._contexts.get(item.handle) is item

    def event_current(self, item: Advertising) -> bool:
        """Whether the event under way is still ``item``'s: a Host stop, a new
        enable or a removal ends it, though the set itself may stay current.
        """
        return self._current_event is item and self.current(item)

    def pawr_current(self, item: Advertising, state: PawrAdvertiser | None) -> bool:
        """Whether ``state`` is still the PAwR train of the current ``item``;
        a disable, removal or restart replaces it.
        """
        return state is not None and item.pawr_state is state and self.current(item)

    def responses_current(
        self, item: Advertising, responses: SubeventResponses
    ) -> bool:
        """Whether the PAwR train of the current ``item`` still listens to
        ``responses``.
        """
        state = item.pawr_state
        return (
            self.current(item)
            and state is not None
            and any(entry is responses for entry in state.listening)
        )

    @contextmanager
    def transmitting(
        self, item: Advertising, *, periodic: bool = False
    ) -> Iterator[None]:
        """One radio runs one event. Each advertising enable controls its own train."""
        self._current_event = item
        self._periodic_event = periodic
        try:
            yield
        finally:
            self._current_event = None

    def _end_event(self, item: Advertising, *, periodic: bool = False) -> None:
        if self._current_event is item and self._periodic_event == periodic:
            self._current_event = None

    def stop(self, item: Advertising, *, event_completed: bool = False) -> None:
        item.enabled = False
        # A Host stop ends the event: a PDU not yet sent is not sent, and one
        # on air ends at once. A connection ends the event through its normal
        # completion.
        if not event_completed:
            self._end_event(item)

    def start(
        self,
        item: Advertising,
        duration_us: int = 0,
        max_events: int = 0,
        *,
        interval_unit_us: int | None = None,
    ) -> None:
        """Start a new duration and event count, including on re-enable (7.8.56)."""
        if not item.enabled:
            self._end_event(item)
            # A new enable takes the configured public address. Re-enabling
            # during an exchange leaves the active advertising identity intact.
            if (
                item.handle != LEGACY_ADVERTISING_HANDLE
                and not OwnAddressType(item.own_address_type).uses_random_fallback
                and (address := self._public_address()) is not None
            ):
                item.address = item.identity_address = address
        if interval_unit_us is not None:
            airtime = advertising_time_us(item)
            item.interval_us = max(
                item.interval_us,
                (airtime + interval_unit_us - 1) // interval_unit_us * interval_unit_us,
            )
        item.enabled = True
        item.enable_count += 1
        item.next_us = self.radio.now_us + 1
        item.events = 0
        item.max_events = max_events
        item.deadline_us = self.radio.now_us + duration_us if duration_us else None

    def expire(self, item: Advertising, reason: int) -> None:
        if item.enabled and self.current(item):
            self.stop(item)
            self.listener.on_advertising_ended(item, reason)

    def report_scan_request(self, item: Advertising, peer: Address) -> None:
        if self.current(item):
            self.listener.on_scan_request(item, peer)

    def reservations(self, exclude: object) -> Iterator[RadioReservation]:
        for item in self._contexts.values():
            if not item.periodic_enabled:
                continue
            state = item.pawr_state
            if state is None:
                if item is not exclude:
                    yield periodic_transmit_window(item)
                continue
            if item is not exclude:
                initiating = self._pending_initiation(item, state.subevent)
                yield subevent_transmit_window(item, initiating is not None)
            for responses in state.listening:
                if responses is not exclude:
                    yield response_receive_window(item, responses)

    def update(self) -> None:
        """End the sets whose duration or event count ran out, and send each
        new PAwR train's first Subevent Data Request once the enabling command
        has completed (Vol 4, Part E, 7.7.65.36).
        """
        for item in tuple(self._contexts.values()):
            if not self.current(item):
                continue
            expired = (
                item.deadline_us is not None and self.radio.now_us >= item.deadline_us
            )
            if item.enabled and (
                expired or (item.max_events and item.events >= item.max_events)
            ):
                self.expire(
                    item,
                    ErrorCode.ADVERTISING_TIMEOUT_ERROR
                    if expired
                    else ErrorCode.LIMIT_REACHED_ERROR,
                )
            # A completion callback may reset or replace any advertising set.
            state = item.pawr_state
            if (
                self.current(item)
                and item.periodic_enabled
                and item.pawr is not None
                and state is not None
                and not state.requested
            ):
                state.requested = True
                self.request_subevent_data(
                    item, state.instance(item.pawr.num_subevents)
                )

    def prepare(self) -> list[PendingOperation]:
        operations = []
        for item in self._contexts.values():
            if not self.current(item):
                continue
            if item.enabled:
                operations.append(
                    PendingOperation(
                        item.next_us,
                        RadioPriority.ADVERTISING,
                        item,
                        partial(self.run, item),
                    )
                )
                if item.deadline_us is not None:
                    # update() ends the set once this wait reaches its deadline.
                    operations.append(
                        PendingOperation(
                            item.deadline_us,
                            RadioPriority.EXPIRY,
                            item,
                            partial(wait_until_us, self.radio, item.deadline_us),
                        )
                    )
            # Periodic trains retain a lifetime independent of ADV_EXT_IND.
            if item.periodic_enabled and item.pawr is not None:
                operations.extend(self._pawr_operations(item))
            elif item.periodic_enabled:
                operations.append(
                    PendingOperation(
                        periodic_transmit_start_us(item),
                        RadioPriority.PERIODIC_TX,
                        item,
                        partial(self.run_periodic, item),
                    )
                )
        return operations

    def _pawr_operations(self, item: Advertising) -> list[PendingOperation]:
        """The next subevent and each pending response listen of a PAwR train."""
        state = item.pawr_state
        assert state is not None and item.pawr is not None
        return [
            PendingOperation(
                subevent_start_us(item) - RADIO_SWITCH_TIME_US,
                RadioPriority.PERIODIC_TX,
                item,
                partial(self._run_subevent, item),
            ),
            *(
                PendingOperation(
                    response_receive_window(item, responses).start_us,
                    RadioPriority.PERIODIC_RX,
                    responses,
                    partial(self._listen_slot, item, responses),
                )
                for responses in state.listening
            ),
        ]

    async def run_periodic(self, item: Advertising) -> None:
        if not self.current(item) or not item.periodic_enabled:
            return
        self.apply_periodic_channel_map(item)
        item.big_info = self._big_info(item.handle, item.periodic_next_us)
        await periodic_transmit(self, item)

    async def _run_subevent(self, item: Advertising) -> None:
        self.skip_missed_subevents(item)
        if (
            item.pawr_state is not None
            and subevent_start_us(item) - RADIO_SWITCH_TIME_US > self.radio.now_us + 1
        ):
            # The radio missed the due subevent. The next is not due yet: the
            # link plans it among the other roles' events, rather than hold
            # the radio until it starts.
            return
        current = self.begin_subevent(item)
        if current is None:
            return
        initiating = self._pending_initiation(item, current.subevent)
        if initiating is not None:
            await self._connect(item, initiating, current.channel, current.start_us)
            self.end_subevent(item, current, transmitted=False, sent=True)
            return
        pdu = self.subevent_indication(item, current).encode()
        sent = await subevent_transmit(
            self.radio,
            self.resource,
            item,
            current,
            pdu,
            self.transmit,
            partial(self.pawr_current, item, current.state),
        )
        self.end_subevent(item, current, transmitted=sent)

    async def _listen_slot(
        self, item: Advertising, responses: SubeventResponses
    ) -> None:
        result = await response_receive(
            self.radio,
            self.resource,
            item,
            responses,
            partial(self.responses_current, item, responses),
        )
        self.slot_completed(item, responses, result)

    def request_subevent_data(self, item: Advertising, current: int) -> None:
        """Ask for the next window of instances; it overrides the outstanding one
        (Vol 4, Part E, 7.7.65.36).
        """
        if not self.current(item):
            return
        timing, state = item.pawr, item.pawr_state
        assert timing is not None and state is not None
        state.window = state.next_window(current, timing.num_subevents)
        self.listener.on_subevent_data_request(
            item,
            state.window.start % timing.num_subevents,
            len(state.window),
        )

    def skip_missed_subevents(self, item: Advertising) -> None:
        """Pass, untransmitted, every instance the radio is already behind."""
        while (
            item.pawr_state is not None and subevent_start_us(item) <= self.radio.now_us
        ):
            current = self.begin_subevent(item, request=False)
            if current is None:
                return
            self.end_subevent(item, current, transmitted=False)

    def begin_subevent(
        self, item: Advertising, *, request: bool = True
    ) -> Subevent | None:
        """Take the next instance's Host data and channel.

        Reaching the first instance of the requested window asks for the next
        window, so the Host has one window's time to answer. A new event first
        applies a channel map update due at its Instant.
        """
        timing, state = item.pawr, item.pawr_state
        if timing is None or state is None or not self.current(item):
            return None
        if state.subevent == 0:
            self.apply_periodic_channel_map(item)
        instance = state.instance(timing.num_subevents)
        for stale in [key for key in state.data if key < instance]:
            del state.data[stale]
        data = state.data.pop(instance, None)
        if request and state.window and instance >= state.window.start:
            self.request_subevent_data(item, instance + 1)
            # A Host callback may disable, remove or restart this train.
            if not self.pawr_current(item, state):
                return None
        return Subevent(
            state,
            instance,
            state.subevent,
            subevent_start_us(item),
            channel_selection_2(
                (item.periodic_counter ^ state.subevent) & LL_EVENT_COUNTER_MASK,
                item.periodic_aa,
                item.periodic_channel_map,
            ),
            data,
        )

    def subevent_indication(self, item: Advertising, current: Subevent) -> ExtendedPdu:
        """AUX_SYNC_SUBEVENT_IND for ``current``; new Host data gets a new DID,
        unlike the previous one and the AUX_ADV_IND's (Core Vol 6, Part B,
        4.4.2.11).
        """
        if current.data is None:
            return subevent_pdu(item)
        used = sorted({item.periodic_did, item.did})
        value = self._random.randrange(PDU_ADV_ADI_DID_MASK + 1 - len(used))
        for did in used:
            value += value >= did
        item.periodic_did = value
        pdu = subevent_pdu(item, current.data.data)
        timing = item.pawr
        assert timing is not None
        if pdu.acad and not fits(
            pdu,
            item.secondary_phy,
            indication_limit_us(timing, item.pawr_response_slots),
            coding=item.secondary_coding.factor(),
        ):
            # Host data that fits without the update indication keeps priority.
            pdu = replace(pdu, acad=b'')
        return pdu

    def end_subevent(
        self,
        item: Advertising,
        current: Subevent,
        *,
        transmitted: bool,
        sent: bool = False,
    ) -> None:
        """Start listening to the requested response slots, or report that the
        AUX_SYNC_SUBEVENT_IND was not sent, then move to the next subevent.

        ``sent`` marks an AUX_CONNECT_REQ in its place: the train still went out,
        but no response follows it (Vol 4, Part E, 7.7.65.37).
        """
        timing, state = item.pawr, item.pawr_state
        if (
            timing is None
            or state is None
            or not self.pawr_current(item, current.state)
            or state.instance(timing.num_subevents) != current.instance
        ):
            return
        entry = current.data
        if entry is not None and entry.slot_count:
            slots = deque(range(entry.slot_start, entry.slot_start + entry.slot_count))
            if transmitted:
                state.listening.append(
                    SubeventResponses(
                        current.subevent,
                        current.start_us,
                        current.channel,
                        slots,
                        transmitted,
                    )
                )
            else:
                self.listener.on_response_report(
                    item,
                    current.subevent,
                    False,
                    [SlotResponse(slot, None) for slot in slots],
                )
                if not self.pawr_current(item, state):
                    return
        state.transmitted |= transmitted or sent
        state.subevent += 1
        if state.subevent == timing.num_subevents:
            self.periodic_completed(item, transmitted=state.transmitted)
            state.subevent = 0
            state.transmitted = False
            state.event += 1

    def slot_completed(
        self, item: Advertising, responses: SubeventResponses, result: SlotResponse
    ) -> None:
        """Record one slot; report the subevent once its last slot has passed."""
        if not self.responses_current(item, responses):
            return
        state = item.pawr_state
        assert state is not None
        responses.slots.popleft()
        responses.responses.append(result)
        if not responses.slots:
            state.listening.remove(responses)
            self.listener.on_response_report(
                item,
                responses.subevent,
                True,
                responses.responses,
            )

    def update_periodic_channel_maps(self, channels: int) -> None:
        """Move every periodic train to the Host's channel classification.

        The Channel Map Update Indication goes out in at least six events before
        its Instant (Core Vol 6, Part B, 4.4.2.12.1; LL.TS 4.2.3.13).
        """
        for item in self._contexts.values():
            if item.periodic_enabled and (
                item.periodic_channel_update is not None
                or channels != item.periodic_channel_map
            ):
                item.periodic_channel_update = (
                    (item.periodic_counter + LL_PERIODIC_CHANNEL_MAP_UPDATE_EVENTS)
                    & LL_EVENT_COUNTER_MASK,
                    channels,
                )

    @staticmethod
    def apply_periodic_channel_map(item: Advertising) -> None:
        """Switch to the new map at the event of its Instant."""
        update = item.periodic_channel_update
        if update is None:
            return
        instant, channels = update
        if counter_distance(item.periodic_counter, instant) < LL_INSTANT_PAST_THRESHOLD:
            item.periodic_channel_map = channels
            item.periodic_channel_update = None

    async def run(self, item: Advertising) -> None:
        """Prepare a complete event and commit its next advertising anchor."""
        if not self.current(item) or not item.enabled:
            return
        item.address, generated = self.privacy.select_local_address(
            item.own_address_type,
            item.identity_address or item.address,
            item.privacy_peer,
        )
        item.local_rpa = item.address if generated else None
        if item.identity_target is not None:
            item.target = self.privacy.target_address(item.identity_target)
        channel = next(
            channel
            for bit, channel in enumerate(LL_ADV_PRIMARY_CHANNELS)
            if item.channel_map & (1 << bit)
        )
        start = self.radio.earliest_start_us(channel, item.primary_phy, transmit=True)
        reservations = self.resource.reservations()
        if reservations:
            duration = advertising_event_time_us(item)
            retry_us = start + item.interval_us
            latest = retry_us
            if item.deadline_us is not None:
                latest = min(latest, item.deadline_us - duration)
            gap = first_radio_gap(reservations, start, duration, latest)
            if gap != start:
                if gap is not None:
                    item.next_us = gap
                elif item.deadline_us is not None and item.deadline_us <= (
                    retry_us + duration
                ):
                    item.next_us = item.deadline_us
                else:
                    item.next_us = retry_us
                return
        enable_count = item.enable_count
        item.events += 1
        with self.transmitting(item):
            if item.extended:
                await advertise_extended(self, item)
            else:
                await advertise_legacy(self, item)
            if not self.event_current(item) or item.enable_count != enable_count:
                return
        item.next_us = max(
            start
            + item.interval_us
            + (0 if item.high_duty else self._random.randint(0, LL_ADV_DELAY_MAX_US)),
            self.radio.now_us + 1,
        )

    def set_periodic_enabled(
        self,
        item: Advertising,
        enable: bool,
        *,
        interval: int | None = None,
        include_adi: bool = False,
    ) -> None:
        if interval is not None:
            item.periodic_interval = interval
        # Re-enabling a running train can still change whether it carries ADI.
        item.periodic_adi = enable and include_adi
        if item.periodic_enabled == enable:
            return
        self._end_event(item, periodic=True)
        interval_us = item.periodic_interval * LL_PERIODIC_INTERVAL_UNIT_US
        next_us = self.radio.now_us + interval_us
        item.pawr_state = None
        if enable:
            duration_us = periodic_time_us(item) + LL_MAFS_US
            phase = first_radio_gap(
                self.resource.reservations(exclude=item),
                next_us,
                duration_us,
                next_us + interval_us - duration_us,
            )
            if phase is not None:
                next_us = phase
            item.periodic_aa = self._new_access_address()
            item.periodic_crc = self._random.getrandbits(PDU_CRC_SIZE * PHY_OCTET_BITS)
            item.periodic_channel_map = self._channel_map()
            item.periodic_channel_update = None
            if item.pawr is not None:
                # RspAA differs from the train's own Access Address (2.1.2).
                item.pawr_state = PawrAdvertiser(
                    self._new_access_address(exclude={item.periodic_aa})
                )
        item.periodic_enabled = enable
        item.periodic_next_us = next_us
        item.periodic_counter = 0
        item.periodic_last_counter = None

    def periodic_completed(
        self, item: Advertising, *, missed: bool = False, transmitted: bool = False
    ) -> None:
        """Advance anchor and counter together, including radio-conflicted events.

        CSA #2 must see the counter of the next actual train event (Core Vol 6,
        Part B, 4.4.2.12); missing an event never refreshes another role's lifetime.
        """
        if transmitted:
            item.periodic_last_counter = item.periodic_counter
        interval_us = item.periodic_interval * LL_PERIODIC_INTERVAL_UNIT_US
        count = (
            max(0, (self.radio.now_us - item.periodic_next_us) // interval_us) + 1
            if missed
            else 1
        )
        item.periodic_next_us += count * interval_us
        item.periodic_counter = (item.periodic_counter + count) & LL_EVENT_COUNTER_MASK
