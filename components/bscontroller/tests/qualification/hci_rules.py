# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""HCI rules both sides of the Upper Tester apply: which packets match, which
reply answers a command, and how long a wait for one lasts. They hold in any
thread."""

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


def ends_connection(event, handle) -> bool:
    """Whether ``event`` reports that the IUT ended connection ``handle``:
    its Disconnection Complete, or the completion of a Reset."""
    if isinstance(event, hci.HCI_Disconnection_Complete_Event):
        return event.connection_handle == handle
    return (
        is_reply(event, hci.HCI_Reset_Command())
        and getattr(event.return_parameters, 'status', None) == ErrorCode.SUCCESS
    )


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
