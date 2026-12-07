# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""LL.TS.p28, Section 4.10.5: Connected Isochronous Stream data paths."""

import random

import pytest

from bscontroller import hci
from tests.qualification.cases import (
    ProcedureMap,
    collect_cases,
    procedure_cases,
    verify_case,
)
from tests.qualification.cis import (
    disconnect_cis,
    establish_peer_cis,
    host_stream,
    resume_stream,
)
from tests.qualification.hci_rules import HCI_REPLY_TIMEOUT_US
from tests.qualification.iso import (
    data_path,
    expect_iso_credits,
    random_sdu,
    sdu_packets,
)
from tests.qualification.upper_tester import send_packets

MAX_PDU = 251
NESN = 0x04
SN = 0x08
NPI = 0x40


def _take_iso(tester, handle):
    return tester.ut.take(
        lambda event: isinstance(event, hci.HCI_IsoDataPacket)
        and event.connection_handle == handle
    )


def _received_sdus(tester, handle):
    while (packet := _take_iso(tester, handle)) is not None:
        assert packet.pb_flag in (0, 2)
        sequence = packet.packet_sequence_number
        if packet.packet_status_flag:
            assert packet.packet_status_flag == 2 and packet.pb_flag == 2
            yield sequence, None
            continue
        size = packet.iso_sdu_length
        data = bytearray(packet.iso_sdu_fragment)
        if packet.pb_flag == 0:
            while True:
                fragment = _take_iso(tester, handle)
                assert fragment is not None and fragment.pb_flag in (1, 3)
                data.extend(fragment.iso_sdu_fragment)
                if fragment.pb_flag == 3:
                    break
        assert len(data) == size
        yield sequence, bytes(data)


def _acknowledge(packet):
    # A Central data PDU with SN=x is acknowledged with NESN=x^1.
    return 0 if packet is None or packet.pdu[0] & SN else NESN


async def send_unidirectional(tester, *, central):
    """Send unframed data in the first subevent of a unidirectional CIS.

    Initial Condition:
        The CIS uses LE 1M, SDU and ISO intervals of 100 ms, FT and NSE of 1
        and BN=1 only in the IUT's transmit direction. Configure HCI input.

    Test Case Configuration:
        LL/CIS/CEN/BV-45-C uses the IUT as Central. LL/CIS/PER/BV-33-C uses
        the IUT as Peripheral.

    Test Steps:
        1. Send an HCI ISO SDU at a scheduled IUT time and serve the first
           subevent after delivery.
        2. Exchange the CIS data PDU and the Lower Tester's NULL PDU in
           Central-then-Peripheral order, with that event's sequence bits.

    Expected Outcome:
        The Lower Tester receives identical data with LLID=0, NPI=0 and
        correct sequence bits and length. The Host receives one credit for
        each HCI ISO packet it submitted on the CIS handle.

    Reference:
        LL.TS.p28, 4.10.5.10, LL/CIS/CEN/BV-45-C and LL/CIS/PER/BV-33-C,
        Tables 4.10-60 to 4.10-62.
    """
    buffers = await tester.ut.command(hci.HCI_LE_Read_Buffer_Size_V2_Command())
    link, air, event = await establish_peer_cis(
        tester,
        central=central,
        interval_us=100_000,
        test_nse=1,
        sdu_sizes=(MAX_PDU, 0) if central else (0, MAX_PDU),
    )
    handle = event.connection_handle
    await data_path(tester, handle, 0, serving=(link, air))
    payload = bytes(range(MAX_PDU))
    fragments = tuple(sdu_packets(handle, 0, payload, buffers))
    assert len(fragments) <= buffers.total_num_iso_data_packets
    run = tester.ut.perform(
        send_packets, *map(bytes, fragments), at_us=tester.ut.next_sync_us
    )
    skipped = max(0, (run.at_us - air.nominal_us) // air.interval_us + 1)
    expected_counter = air.counter + skipped

    def header(packet):
        if central:
            return _acknowledge(packet)
        return (air.counter & 1) * NESN

    counter, packet = await air.until_payload(header=header)
    assert counter == expected_counter, (run.at_us, expected_counter, counter)
    pdu = packet.pdu
    assert pdu[0] & (0x03 | NPI | SN | NESN) == (counter & 1) * SN
    assert pdu[1] == len(payload) and pdu[2:] == payload
    await expect_iso_credits(tester, handle, len(fragments), serving=(link, air))


async def receive_unidirectional(tester, *, central):
    """Receive unframed data in the first subevent of a unidirectional CIS.

    Initial Condition:
        The CIS uses LE 1M, SDU and ISO intervals of 100 ms, FT and NSE of 1
        and BN=1 only in the IUT's receive direction. Configure HCI output.

    Test Case Configuration:
        LL/CIS/CEN/BV-46-C uses the IUT as Central. LL/CIS/PER/BV-34-C uses
        the IUT as Peripheral.

    Test Steps:
        1. In the first subevent exchange the IUT's NULL PDU and one payload
           PDU with LLID=0 and NPI=0, in Central-then-Peripheral order.
        2. Observe the data the IUT forwards on the CIS handle.

    Expected Outcome:
        The IUT sends a NULL PDU and forwards the successful SDU intact to
        the Host. The Peripheral IUT acknowledges the payload in its reply.

    Reference:
        LL.TS.p28, 4.10.5.11, LL/CIS/CEN/BV-46-C and LL/CIS/PER/BV-34-C,
        Tables 4.10-63 to 4.10-65.
    """
    link, air, event = await establish_peer_cis(
        tester,
        central=central,
        interval_us=100_000,
        test_nse=1,
        sdu_sizes=(0, MAX_PDU) if central else (MAX_PDU, 0),
    )
    handle = event.connection_handle
    await data_path(tester, handle, 1, serving=(link, air))
    payload = bytes(range(MAX_PDU))
    counter = air.counter
    delivery_us = air.nominal_us + event.cis_sync_delay
    pdu = (await air.exchange(payload, header=(counter & 1) * SN)).pdu
    ack = ((counter & 1) ^ (not central)) * NESN
    assert pdu[0] & (0x03 | NPI | SN | NESN) == NPI | ack
    assert pdu[1:] == b'\x00'
    await tester.wait(max(1, delivery_us - tester.radio.now_us + 1))
    assert [(seq, data) for seq, data in _received_sdus(tester, handle) if data] == [
        (counter, payload)
    ]


async def _sample_directions(tester, air, event, source, *, from_host, to_host):
    """Count fifty events of Host and Lower Tester SDUs.

    The Host feeds ``source`` in either case. With ``from_host``, the count
    starts when the first Host SDU reaches the air: HCI defines no latency.
    """
    handle = event.connection_handle
    sent = received = 0
    expected = {}
    rng = random.Random(air.counter)
    events = 0
    deadline = tester.radio.now_us + HCI_REPLY_TIMEOUT_US
    while events < 50:
        sequence = air.counter & 1
        delivery_us = air.nominal_us + event.cis_sync_delay
        to_iut = rng.randbytes(32)
        expected[air.counter] = to_iut
        if air.link.central:

            def header(packet):
                return sequence * SN | _acknowledge(packet)
        else:
            header = sequence * (SN | NESN)
        packet = await air.exchange(to_iut, header=header, expect_rx=None)
        if packet is not None and packet.pdu[2:]:
            assert from_host
            assert packet.pdu[0] & (0x03 | NPI) == 0
            source.take(packet.pdu[2:])
            sent += 1
        # Allow for the Peripheral's SDU synchronization reference at the
        # end of a CIS event with this unframed FT=1 configuration.
        await tester.wait(max(1, delivery_us - tester.radio.now_us + 1))
        for counter, output in _received_sdus(tester, handle):
            assert to_host
            if output is not None:
                assert counter in expected, f'unexpected ISO SDU sequence {counter}'
                assert output == expected.pop(counter)
                received += 1
        if from_host and not sent:
            assert tester.radio.now_us < deadline, 'no Host SDU within 1 s'
            continue
        events += 1
    return sent, received


async def configure_one_direction_at_a_time(tester, *, central):
    """Enable each CIS data path independently while both sides send SDUs.

    Initial Condition:
        The IUT has a LE 1M ACL to the Lower Tester and enables ISO Channels
        Host Support. Establish an unframed bidirectional CIS using 20 ms
        ISO and SDU intervals and FT, BN and NSE of 1.

    Test Case Configuration:
        LL/CIS/CEN/BV-61-C uses the IUT as Central. LL/CIS/PER/BV-51-C uses
        the IUT as Peripheral.

    Test Steps:
        1. Set up HCI input only. Feed both directions for 50 events, then
           enable HCI output and feed both for 50 more events.
        2. Disconnect and establish a fresh CIS without data paths.
        3. Repeat with HCI output first and HCI input enabled later.
        4. Disconnect the second CIS.

    Expected Outcome:
        The disabled path delivers no payload. Enabled paths convey their
        corresponding SDUs and meet the 48-of-50 verdict thresholds.

    Reference:
        LL.TS.p28, 4.10.5.15, LL/CIS/CEN/BV-61-C and LL/CIS/PER/BV-51-C,
        Tables 4.10-72 and 4.10-73.
    """
    link = None
    for direction in (0, 1):
        link, air, event = await establish_peer_cis(
            tester, central=central, link=link, test_nse=1
        )
        handle = event.connection_handle
        await data_path(tester, handle, direction, serving=(link, air))
        source = await host_stream(air, handle, random_sdu(air.counter + 1, 32))
        sent, received = await _sample_directions(
            tester,
            air,
            event,
            source,
            from_host=direction == 0,
            to_host=direction == 1,
        )
        if direction == 0:
            assert sent >= 48 and received == 0
        else:
            assert sent == 0 and received >= 48
            # The IUT discarded the SDUs sent without an input path.
            await source.stop()
        await data_path(tester, handle, 1 - direction, serving=(link, air))
        if direction == 1:
            source = await host_stream(air, handle, random_sdu(air.counter + 1, 32))
        resume_stream(air, source)
        sent, received = await _sample_directions(
            tester, air, event, source, from_host=True, to_host=True
        )
        if direction == 0:
            assert sent >= 48 and received > 0
        else:
            assert sent > 0 and received >= 48
        # The IUT sends the queued SDUs before the CIS closes.
        await source.stop()
        await disconnect_cis(tester, link, handle, air)
        if central:
            await tester.ut.command(hci.HCI_LE_Remove_CIG_Command(1), serving=(link,))


async def receive_variable_pdu_sizes(tester, *, central):
    """Receive an unframed CIS with fixed and variable SDU lengths.

    Initial Condition:
        The IUT has a receive-only CIS using LE 1M, Max_SDU=Max_PDU=251,
        20 ms ISO and SDU intervals, BN=FT=1 in the receive direction and
        four subevents per event. Configure HCI output on the CIS.

    Test Case Configuration:
        LL/CIS/CEN/BV-62-C uses the IUT as Central. LL/CIS/PER/BV-53-C uses
        the IUT as Peripheral.

    Test Steps:
        1. Send 20 SDUs of 251 bytes, then 20 of 76 bytes, transmitting on
           every subevent.
        2. Send 20 more SDUs with random lengths from 1 through 251 bytes.
           Each length differs from the previous SDU length.

    Expected Outcome:
        At least 90% of the SDUs and the first at each size transition are
        forwarded. Every successful HCI ISO SDU matches the transmitted data.

    Reference:
        LL.TS.p28, 4.10.5.17, LL/CIS/CEN/BV-62-C and LL/CIS/PER/BV-53-C,
        Table 4.10-76.
    """
    link, air, event = await establish_peer_cis(
        tester, central=central, receive_only=True, test_nse=4, offset_us=2500
    )
    handle = event.connection_handle
    await data_path(tester, handle, 1, serving=(link, air))
    air.skip_elapsed()
    while air.subevent:
        await air.exchange(expect_rx=None)
    rng = random.Random(0)
    reduced = (MAX_PDU * 3 + 9) // 10
    previous = reduced
    expected = {}
    delivered = set()
    transitions = set()
    for index in range(60):
        if index < 20:
            size = MAX_PDU
        elif index < 40:
            size = reduced
        else:
            size = rng.randrange(1, MAX_PDU)
            if size >= previous:
                size += 1
            previous = size
        payload = rng.randbytes(size)
        expected[air.counter] = payload
        if index in (20, 40):
            transitions.add(air.counter)
        header = (air.counter & 1) * SN
        for _ in range(air.nse):
            packet = await air.exchange(payload, header=header)
            assert packet.pdu[0] & NPI and packet.pdu[1:] == b'\x00'
        await tester.wait(1)
        for counter, output in _received_sdus(tester, handle):
            if output is not None:
                assert counter in expected, f'unexpected ISO SDU sequence {counter}'
                assert output == expected.pop(counter)
                delivered.add(counter)
    assert len(delivered) >= 54
    assert transitions <= delivered


PROCEDURES = ProcedureMap()

# Check the data and flow-control credit independently of the ACL exchange.
PROCEDURES |= procedure_cases(
    send_unidirectional,
    {
        'LL/CIS/CEN/BV-45-C': ('Send Unidirectional CIS, Central', {'central': True}),
        'LL/CIS/PER/BV-33-C': (
            'Send Unidirectional CIS, Peripheral',
            {'central': False},
        ),
    },
)

# The direction with BN=0 carries NULL PDUs only.
PROCEDURES |= procedure_cases(
    receive_unidirectional,
    {
        'LL/CIS/CEN/BV-46-C': (
            'Receive Unidirectional CIS, Central',
            {'central': True},
        ),
        'LL/CIS/PER/BV-34-C': (
            'Receive Unidirectional CIS, Peripheral',
            {'central': False},
        ),
    },
)

# Both roles enable the data sink and source in opposite orders on fresh CISes.
PROCEDURES |= procedure_cases(
    configure_one_direction_at_a_time,
    {
        'LL/CIS/CEN/BV-61-C': ('CIS Data Path Setup, Central', {'central': True}),
        'LL/CIS/PER/BV-51-C': ('CIS Data Path Setup, Peripheral', {'central': False}),
    },
)

# Each role receives all three SDU length phases with the same air procedure.
PROCEDURES |= procedure_cases(
    receive_variable_pdu_sizes,
    {
        'LL/CIS/CEN/BV-62-C': ('Variable PDU Size, Central', {'central': True}),
        'LL/CIS/PER/BV-53-C': ('Variable PDU Size, Peripheral', {'central': False}),
    },
)


@pytest.mark.parametrize(
    'identifier,description,procedure,parameters,marks',
    collect_cases(PROCEDURES),
)
async def test_cis_data_path(
    air_iut, identifier, description, procedure, parameters, marks
):
    await verify_case(air_iut, identifier, description, procedure, parameters, marks)
