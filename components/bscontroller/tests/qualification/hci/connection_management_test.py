# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""HCI.TS.p39, Section 4.13: LE Connection Management."""

import pytest

from bscontroller import hci
from bscontroller.linklayer import (
    LL_ADV_PRIMARY_CHANNELS,
    LL_IFS_US,
    AdvertisingPduType,
)
from bscontroller.radio.base import Phy
from tests.qualification import privacy as privacy_peer
from tests.qualification.cases import (
    ProcedureMap,
    collect_cases,
    procedure_cases,
    verify_case,
)
from tests.qualification.hci_commands import create_connection
from tests.qualification.packets import (
    PEER_ADDRESS,
    LinkParameters,
    adv_pdu,
    aux_pointer,
    ext_pdu,
)
from tests.qualification.peer import PeerLink, establish, exchange_iut_features

ErrorCode = hci.HCI_ErrorCode
PUBLIC_PEER = hci.Address(bytes(PEER_ADDRESS), hci.AddressType.PUBLIC_DEVICE)


async def read_phy(tester):
    """LE Read PHY Command.

    Initial Condition:
        Establish an LE 1M ACL with the Lower Tester; either IUT role is allowed.
        This vector selects the IUT as Peripheral.

    Test Steps:
        The source describes an unnumbered procedure:
        - The Upper Tester sends LE Read PHY with the current connection handle.
        - The IUT returns Command Complete containing that handle and TX_PHY /
          RX_PHY values matching the active connection.

    Observation Setup:
        Establish the LE 1M Peripheral ACL before the procedure. Check Success,
        matching opcode, command credit, handle and both PHY fields. Disconnect
        in a separate postamble, not an additional source step.

    Expected Outcome:
        Pass verdict: the command succeeds, returns the submitted handle, and
        reports LE 1M for TX and RX, matching the established link.

    Reference:
        HCI.TS.p39.pdf, Section 4.13, HCI/CM/BV-03-C;
        PDF/printed page 281, Figure 4.135.
        Source reference [9], Section 7.8.47.
    """
    link = await establish(tester)
    result = await tester.ut.command(
        hci.HCI_LE_Read_PHY_Command(link.handle), serving=(link,)
    )
    assert result.connection_handle == link.handle
    assert result.tx_phy == result.rx_phy == Phy.LE_1M
    await link.disconnect()


async def unsupported_initiating_phys(tester):
    """LE Extended Create Connection With Unsupported PHY.

    Initial Condition:
        The IUT has no connection or pending initiation. It declares support for
        LE 1M, LE 2M and LE Coded; the other five mask bits are RFU.

    Test Steps:
        The source describes an unnumbered repeated procedure. For each RFU
        or unsupported Initiating_PHYs bit, send Extended Create Connection
        with only that bit set and otherwise valid parameters, and receive
        an error response. This implementation covers all eight bit positions,
        excluding the declared supported 1M, 2M and Coded bits.

    Expected Outcome:
        Pass verdict: every unsupported bit is rejected with 0x11, the matching
        opcode and one credit in Command Status. The source explicitly passes
        without stimuli if all eight bits are supported; that branch does not
        apply to this IUT.

    Source Correction:
        The prose, Figure 4.139 and verdict name Command Complete. Core Vol 4,
        Part E, Section 7.8.66 defines Command Status for this command, including
        unsupported PHY rejection. Amber supports that event-name correction;
        it is not claimed as adopted SIG errata.

    Reference:
        HCI.TS.p39.pdf, Section 4.13, HCI/CM/BI-01-C;
        PDF/printed page 287, Figure 4.139; source reference [9], Section 7.8.66.
    """
    supported = hci.PhyBit.LE_1M | hci.PhyBit.LE_2M | hci.PhyBit.LE_CODED
    for bit in range(8):
        if not supported & (1 << bit):
            await tester.ut.command(
                create_connection(extended=True, initiating_phys=1 << bit),
                ErrorCode.UNSUPPORTED_FEATURE_OR_PARAMETER_VALUE_ERROR,
            )


async def cancel_without_pending_attempt(tester, *, extended=False):
    """LE Create Connection Cancel, Command Disallowed.

    Initial Condition:
        No IUT initiation is pending. The Lower Tester uses a public address
        and advertises ADV_IND on all supported primary channels until connected.

    Test Case Configuration:
        HCI/CM/BI-02-C: LE Create Connection.
        HCI/CM/BI-03-C: LE Extended Create Connection.

    Test Steps:
        1. Send LE Create Connection Cancel.
        2. Require Command Complete with Command Disallowed (0x0C).
        3. Send the Table 4.87 connect command with Peer_Address_Type = 0x00
           and the Lower Tester's public address; require successful Command
           Status. BI-02 selects legacy, BI-03 selects Extended Create Connection.
        4. The Lower Tester begins sending ADV_IND on supported primary channels.
        5. Receive the IUT's CONNECT_IND following an ADV_IND.
        6. Receive connection completion with the public peer's address/type.
        7. Send LE Create Connection Cancel again.
        8. Require Command Complete with Command Disallowed (0x0C).

    Observation Setup:
        Before step 1, enable the connection-complete subevent selected by the
        command contract: legacy for BI-02, enhanced for BI-03. Require that
        exact event type during establishment. Disconnect after step 8.

    Expected Outcome:
        Pass verdict: both Cancel commands return Command Complete with 0x0C,
        matching opcode and credit. Creation succeeds with the public peer.

    Source Correction:
        The verdict's steps 3 and 8 mean steps 2 and 8: step 3 is successful
        command submission, not a failed Cancel response. Step 6's legacy event
        name applies to BI-02; for Extended Create Connection in BI-03, use
        Enhanced Connection Complete per Core Vol 4, Part E, Section 7.8.66.
        Amber supports these Core-consistent readings, not adopted errata.

    Reference:
        HCI.TS.p39.pdf, Section 4.13.1, HCI/CM/BI-02-C and HCI/CM/BI-03-C;
        PDF/printed pages 289-290, Table 4.87 and Figure 4.141, steps 1-8.
        Source reference [11], Section 7.8.13.
    """
    complete = (
        hci.HCI_LE_Enhanced_Connection_Complete_Event
        if extended
        else hci.HCI_LE_Connection_Complete_Event
    )
    await tester.ut.masks(le=1 << (complete.subevent_code - 1))
    await tester.ut.command(
        hci.HCI_LE_Create_Connection_Cancel_Command(),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
    )
    link = await establish(
        tester,
        central=True,
        extended=extended,
        peer_address=PUBLIC_PEER,
        advertising_channels=LL_ADV_PRIMARY_CHANNELS,
        connection_complete_event=complete,
    )
    await tester.ut.command(
        hci.HCI_LE_Create_Connection_Cancel_Command(),
        ErrorCode.COMMAND_DISALLOWED_ERROR,
        serving=(link,),
    )
    await link.disconnect(local=True)


async def reject_connected_peer(tester, *, extended=False):
    """Connection Attempt Rejected When Connected to the Peer.

    Initial Condition:
        The Lower Tester advertises ADV_IND with a public address on all primary
        channels and continues advertising after the first connection.

    Test Case Configuration:
        HCI/CM/BI-04-C: LE Create Connection.
        HCI/CM/BI-05-C: LE Extended Create Connection.

    Test Steps:
        1. Send the Table 4.88 connect command with Peer_Address_Type = 0x00
           and the Lower Tester's public address; require successful Command Status.
        2. The Lower Tester begins sending ADV_IND on supported primary channels.
        3. Receive the IUT's CONNECT_IND following an ADV_IND.
        4. Receive the Table 4.88 connection-complete event with the public peer's
           address/type: legacy for BI-04, enhanced for BI-05.
        5. The Lower Tester continues sending ADV_IND.
        6. Send the same Table 4.88 command with the same public peer address/type.
        7. Select the IUT's response alternative:
           7A.1. Command Status returns Connection Already Exists (0x0B).
           7B.1. Alternatively, receive successful Command Status.
           7B.2. Then require the Table 4.88 connection-complete event with
                 Status = Connection Already Exists (0x0B).

    Observation Setup:
        Enable the exact Table 4.88 completion subevent before step 1, rather
        than treating legacy and enhanced events as interchangeable. Advertise
        on all supported primary channels. After step 7, verify the original
        ACL still exchanges data, then disconnect in a separate postamble.

    Expected Outcome:
        Pass verdict: alternative 7A returns Command Status with 0x0B, or
        alternative 7B returns successful status followed by connection completion
        with 0x0B. The original connection is not replaced or corrupted.

    Reference:
        HCI.TS.p39.pdf, Section 4.13.2, HCI/CM/BI-04-C and HCI/CM/BI-05-C;
        PDF/printed pages 290-292, Table 4.88 and Figure 4.142.
        Source reference [11], Sections 7.8.12 and 7.8.66.
    """
    complete = (
        hci.HCI_LE_Enhanced_Connection_Complete_Event
        if extended
        else hci.HCI_LE_Connection_Complete_Event
    )
    await tester.ut.masks(le=1 << (complete.subevent_code - 1))
    link = await establish(
        tester,
        central=True,
        extended=extended,
        peer_address=PUBLIC_PEER,
        advertising_channels=LL_ADV_PRIMARY_CHANNELS,
        connection_complete_event=complete,
    )
    for channel in LL_ADV_PRIMARY_CHANNELS:
        await tester.transmit(channel, adv_pdu(address=PUBLIC_PEER))
    result = await tester.ut.command(
        create_connection(
            extended=extended,
            peer_address=PUBLIC_PEER,
            peer_address_type=PUBLIC_PEER.address_type,
        ),
        (ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR, ErrorCode.SUCCESS),
        serving=(link,),
    )
    if result.status == ErrorCode.SUCCESS:
        event = await tester.ut.event(complete, serving=(link,))
        assert type(event) is complete
        assert event.status == ErrorCode.CONNECTION_ALREADY_EXISTS_ERROR
    await link.exchange()
    await link.disconnect(local=True)


async def privacy_timeout_during_connection_response(tester):
    """Extended Scanning with Device Privacy, RPA Timeout During Connection Initiation.

    Initial Condition:
        Mutual IRKs are configured; device privacy accepts identity advertising.
        The Lower Tester uses its identity before rotating to a fresh peer RPA.

    Test Steps:
        1. Send Extended Create Connection with own type 2 and peer identity.
        2. Advertise ADV_EXT_IND pointing to connectable AUX_ADV_IND on LE 1M.
        3. Receive AUX_CONNECT_REQ and retain its actual InitA and AdvA.
        4-5. Simulate peer RPA timeout between request and response by replacing
             identity AdvA with a newly generated valid RPA in AUX_CONNECT_RSP.
        6. Receive LE Enhanced Connection Complete.

    Expected Outcome:
        Connection establishment succeeds. Peer_Address is the peer identity,
        Peer_Resolvable_Private_Address is the response's new RPA, and
        Local_Resolvable_Private_Address is the InitA actually transmitted.

    Reference:
        HCI.TS.p39, HCI/CM/BV-04-C, pages 282-283, Figure 4.136;
        Core Vol 4, Part E, 7.7.65.10; Vol 6, Part B, 4.4.4.2 and 6.4.
    """
    await privacy_peer.add_peer(tester, device=True)
    await tester.ut.command(create_connection(extended=True, own_address_type=2))
    rotated = privacy_peer.private_address(privacy_peer.PEER_IRK, 0x512345)
    for attempt in range(20):
        start = tester.radio.now_us + 1000
        channel = 37 + attempt % 3
        await tester.transmit(
            channel,
            ext_pdu(
                mode=1,
                adi=0x3000,
                aux=aux_pointer(0, 900),
            ),
            start_us=start,
        )
        end = await tester.transmit(
            0,
            ext_pdu(
                mode=1,
                adi=0x3000,
                address=PEER_ADDRESS,
            ),
            start_us=start + 900,
        )
        request = await tester.receive(0, duration_us=500)
        if request is None:
            continue
        assert request.pdu[0] & 15 == AdvertisingPduType.CONNECT_IND
        assert abs(request.start_us - end - LL_IFS_US) <= 2
        local = hci.Address(request.pdu[2:8])
        privacy_peer.check_private_address(local, privacy_peer.LOCAL_IRK)
        assert request.pdu[8:14] == bytes(PEER_ADDRESS)
        await tester.transmit(
            0,
            ext_pdu(
                kind=AdvertisingPduType.AUX_CONNECT_RSP,
                address=rotated,
                target=local,
            ),
            start_us=request.end_us + LL_IFS_US,
        )
        event = await tester.ut.event(hci.HCI_LE_Enhanced_Connection_Complete_Event)
        assert event.status == 0 and event.role == hci.Role.CENTRAL
        assert event.peer_address == PEER_ADDRESS and event.peer_address_type == 3
        assert event.peer_resolvable_private_address == rotated
        assert event.local_resolvable_private_address == local
        parameters = LinkParameters.decode(request.pdu[14:])
        link = PeerLink(tester, parameters, request.end_us, central=True, csa2=True)
        link.anchor = request.end_us + 2500 + parameters.window_offset * 1250
        link.handle = event.connection_handle
        await link.exchange()
        await link.disconnect(local=True)
        return
    raise AssertionError('AUX_CONNECT_REQ absent after twenty advertising events')


async def peer_sca_unsupported(tester):
    """Request Sleep Clock Accuracy from a peer without SCA Updates.

    Initial Condition:
        The IUT has an ACL connection and has exchanged features with a
        Lower Tester that does not support Sleep Clock Accuracy Updates.

    Test Steps:
        1. Send LE Request Peer SCA with the current ACL handle.
        2. Observe Command Status. After a successful Command Status,
           observe LE Request Peer SCA Complete.

    Expected Outcome:
        Command Status or the completion event reports Unsupported Remote
        Feature (0x1A). The completion, if present, identifies the ACL.

    Reference:
        HCI.TS.p39, HCI/CM/BV-07-C, Section 4.13, Figure 4.140.
    """
    rejected = ErrorCode.UNSUPPORTED_REMOTE_FEATURE_ERROR
    await tester.ut.masks()
    link = await establish(tester, central=True)
    await exchange_iut_features(tester, link)
    status = await tester.ut.command(
        hci.HCI_LE_Request_Peer_SCA_Command(link.handle),
        (ErrorCode.SUCCESS, rejected),
        serving=(link,),
    )
    if status.status == ErrorCode.SUCCESS:
        completion = await tester.ut.event(
            hci.HCI_LE_Request_Peer_SCA_Complete_Event, serving=(link,)
        )
        assert (completion.status, completion.connection_handle) == (
            rejected,
            link.handle,
        )


PROCEDURES = ProcedureMap()

# Verify the connection handle and current transmit/receive PHY from Read PHY.
PROCEDURES |= procedure_cases(
    read_phy,
    {
        'HCI/CM/BV-03-C': (
            'LE Read PHY Command',
            {},
        ),
    },
)

# Verify rejection of each unsupported or RFU Initiating_PHYs bit.
PROCEDURES |= procedure_cases(
    unsupported_initiating_phys,
    {
        'HCI/CM/BI-01-C': (
            'LE Extended Create Connection With Unsupported PHY',
            {},
        ),
    },
)

# Verify Cancel rejection when no legacy or extended creation is pending.
PROCEDURES |= procedure_cases(
    cancel_without_pending_attempt,
    {
        'HCI/CM/BI-02-C': (
            'LE Create Connection Cancel, Command Disallowed',
            {},
        ),
        'HCI/CM/BI-03-C': (
            'LE Create Connection Cancel, Command Disallowed',
            {'extended': True},
        ),
    },
)

# Verify rejection of a second connection attempt to an already connected peer.
PROCEDURES |= procedure_cases(
    reject_connected_peer,
    {
        'HCI/CM/BI-04-C': (
            'Connection Attempt Rejected When Connected to the Peer',
            {},
        ),
        'HCI/CM/BI-05-C': (
            'Connection Attempt Rejected When Connected to the Peer',
            {'extended': True},
        ),
    },
)

# Verify that Enhanced Connection Complete reports the actual local and peer addresses
# when the peer RPA changes between AUX_CONNECT_REQ and AUX_CONNECT_RSP.
PROCEDURES |= procedure_cases(
    privacy_timeout_during_connection_response,
    {
        'HCI/CM/BV-04-C': (
            'Extended Scanning with Device Privacy, '
            'RPA Timeout During Connection Initiation',
            {},
        ),
    },
)

# Confirm the peer's missing SCA Updates capability is reported to the Host.
PROCEDURES |= procedure_cases(
    peer_sca_unsupported,
    {
        'HCI/CM/BV-07-C': (
            'Request Sleep Clock Accuracy, unsupported SCA Update Feature',
            {},
        )
    },
)
RADIO_CASES = tuple(
    identifier for identifier in PROCEDURES if identifier != 'HCI/CM/BI-01-C'
)


@pytest.mark.parametrize(
    'identifier,description,procedure,parameters,marks',
    collect_cases(PROCEDURES, radio_cases=RADIO_CASES),
)
async def test_connection_management_commands(
    hci_iut, identifier, description, procedure, parameters, marks
):
    await verify_case(hci_iut, identifier, description, procedure, parameters, marks)


@pytest.mark.parametrize(
    'identifier,description,procedure,parameters,marks',
    collect_cases(PROCEDURES, radio_cases=RADIO_CASES, radio=True),
)
async def test_connection_management_radio(
    air_iut, identifier, description, procedure, parameters, marks
):
    await verify_case(air_iut, identifier, description, procedure, parameters, marks)
