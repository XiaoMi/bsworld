# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

import asyncio
import logging
import os
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from bs2g4phy import BSIM_IO_TIMEOUT_SECONDS, ChannelAttenuation, PhySimulation

from bscontroller import RadioController, hci
from bscontroller.hci.backend import RadioBackend
from bscontroller.hci.controller import Controller
from bscontroller.radio.babblesim import BabbleSimRadio
from bscontroller.radio.base import Phy
from tests.qualification.air_tester import AirTester, MultiAirTester
from tests.qualification.cases import protocol_labels
from tests.qualification.hci_tester import IUT_HANDOFF_US, IUT_STEP_US, HciTester
from tests.qualification.packets import IUT_ADDRESS, airtime_us
from tests.qualification.upper_tester import UtInbox, UtRunner


def pytest_configure(config):
    config.addinivalue_line(
        'markers', 'radio_peers(count, factory): independent lower-tester radios'
    )
    config.addinivalue_line(
        'markers', 'limited: sub-microsecond timing approximated at 1-us resolution'
    )
    config.addinivalue_line(
        'markers',
        'source_conflict: unresolved source procedure or verdict requirements',
    )


def pytest_collection_modifyitems(items):
    seen = {}
    for item in items:
        callspec = getattr(item, 'callspec', None)
        if not callspec or not {'identifier', 'procedure'} <= callspec.params.keys():
            continue
        identifier = callspec.params['identifier']
        if identifier in seen:
            raise pytest.UsageError(
                f'Duplicate {identifier} in {seen[identifier]} and {item.nodeid}'
            )
        seen[identifier] = item.nodeid


@pytest.fixture(scope='session', autouse=True)
def lower_tester_airtime():
    """The Lower Tester's airtime (``packets.airtime_us``) is the IUT radio's
    (``Phy.airtime_us``) for every PHY and LE Coded S=2/S=8, at every PDU size
    from an empty payload (2 octets) to a 255-octet one: a divergence fails
    every case."""
    for phy in Phy:
        for coding in (2, 8) if phy == Phy.LE_CODED else (8,):
            for size in range(2, 2 + 255 + 1):
                assert airtime_us(phy, size, coding) == phy.airtime_us(size, coding), (
                    phy,
                    coding,
                    size,
                )


# Whether the test's call passed, for its fixtures' teardown.
CALL_PASSED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == 'call':
        item.stash[CALL_PASSED] = report.passed
    callspec = getattr(item, 'callspec', None)
    if (
        report.when == 'call'
        and report.passed
        and callspec
        and {'identifier', 'procedure'} <= callspec.params.keys()
    ):
        verdict = 'PARTIAL' if protocol_labels(callspec.params['marks']) else 'PASS'
        prop = ('protocol_verdict', verdict)
        report.user_properties.append(prop)
        item.user_properties.append(prop)
    return report


@pytest_asyncio.fixture
async def hci_iut(tmp_path, request):
    with (tmp_path / 'protocol.log').open('w') as trace:
        trace.write(f'TEST {request.node.nodeid}\n')
        tester = HciTester(trace)
        tester.ut.input = Controller(
            'iut',
            public_address=IUT_ADDRESS,
            backend=RadioBackend(SimpleNamespace(now_us=0)),
        )
        tester.ut.input.set_packet_sink(tester.ut)
        yield tester


@pytest_asyncio.fixture
async def air_iut(tmp_path, request, controller_log):
    if not os.environ.get('BSIM_OUT_PATH'):
        pytest.skip('set BSIM_OUT_PATH to run real-PHY Controller behavior tests')
    assert IUT_STEP_US <= IUT_HANDOFF_US, 'the IUT step exceeds the handoff'
    scan_max_coded_range_m = int(os.environ.get('BSIM_SCAN_MAX_CODED_RANGE_M', '0'))
    assert scan_max_coded_range_m >= 0
    sim_id = f'bscontroller_ll_{uuid.uuid4().hex[:12]}'
    (tmp_path / 'sim_id.txt').write_text(sim_id)
    worker = RadioController(
        'iut',
        public_address=str(IUT_ADDRESS).split('/')[0],
        hci_snoop_file=tmp_path / 'hci.snoop',
        # The IUT reads the tester's messages every step; each names the
        # IUT time to act at, a handoff ahead.
        inbox_poll_us=IUT_STEP_US,
    )
    # The lower tester injects/observes RF without modeling IUT hardware delays.
    radio = BabbleSimRadio(switch_time_us=0)
    peer_config = request.node.get_closest_marker('radio_peers')
    peers = [
        BabbleSimRadio(switch_time_us=0)
        for _ in range(peer_config.args[0] if peer_config else 0)
    ]
    peer_tasks = []
    simulation = PhySimulation(
        sim_id,
        log_dir=tmp_path,
        channel=ChannelAttenuation(default_attenuation_db=45),
        dump=True,
        crc_error_data=True,
    )
    iut_endpoint = simulation.add_device()
    tester_endpoint = simulation.add_device()
    peer_endpoints = [simulation.add_device() for _ in peers]
    with simulation:
        with (tmp_path / 'protocol.log').open('w') as trace:
            tester = (MultiAirTester if peers else AirTester)(radio, trace)
            tester.phy_results = simulation.results_dir
            # The default simulated path has colocated endpoints and no range delay.
            tester.scan_max_coded_range_m = scan_max_coded_range_m
            trace.write(f'TEST {request.node.nodeid}\n')
            trace.write(
                f'IXIT TSPX_scan_max_coded_range={tester.scan_max_coded_range_m} m\n'
            )
            tester_loop = asyncio.get_running_loop()

            async def attach():
                # The Upper Tester sits at the IUT's HCI, in the IUT's thread.
                port = await worker.host_port()
                post = tester_loop.call_soon_threadsafe
                runner = UtRunner(
                    port,
                    lambda packet, arrival, time_us, run: post(
                        tester.ut.on_packet, packet, arrival, time_us, run
                    ),
                    lambda run, packets: post(tester.ut.note_sent, run, packets),
                    lambda arrival: post(tester.ut.claim, arrival),
                )
                return runner

            try:
                worker.start(iut_endpoint)
                # Attach before the IUT's first grant: this wall-clock loop
                # does not advance the tester's PHY time while it waits.
                attached = worker.call(attach)
                radio.connect(tester_endpoint)
                tester.peers = []
                for endpoint, peer_radio in zip(peer_endpoints, peers, strict=True):
                    peer_radio.connect(endpoint)
                    peer = peer_config.kwargs['factory'](
                        peer_radio, endpoint.dev_id - 1, trace
                    )
                    tester.peers.append(peer)
                    peer_tasks.append(asyncio.create_task(peer.run()))
                simulation.synchronize()
                await asyncio.wait_for(
                    radio.connection.wait(0), BSIM_IO_TIMEOUT_SECONDS
                )
                tester.ut.runner = await asyncio.wait_for(
                    attached, BSIM_IO_TIMEOUT_SECONDS
                )
                tester.ut.inbox = UtInbox(worker)
                await tester.ut.command(hci.HCI_Reset_Command())
                await tester.ut.masks()
                yield tester
                if radio.connection.read_fd is not None:
                    # Stop the IUT at a set IUT time, as any other input, and
                    # let the PHY complete the grants up to it and dump.
                    tester.ut.inbox.post(tester.ut.handoff_us, worker.stop)
                    await tester.wait(IUT_HANDOFF_US)
                # Each Upper Tester run of a test that passed must have
                # ended, checked; the error of any is the test's.
                tester.ut.check_runs(ended=request.node.stash.get(CALL_PASSED, False))
            finally:
                worker.stop()
                try:
                    for task in peer_tasks:
                        task.cancel()
                    peer_results = await asyncio.gather(
                        *peer_tasks, return_exceptions=True
                    )
                    # The lower testers release PHY time, so the IUT can
                    # finish its request before it closes.
                    for peer_radio in peers:
                        peer_radio.close()
                    radio.close()
                finally:
                    worker.close()
                for result in peer_results:
                    if isinstance(result, BaseException) and not isinstance(
                        result, asyncio.CancelledError
                    ):
                        raise result


@pytest.fixture
def controller_log(tmp_path):
    logger = logging.getLogger('bscontroller.le_controller')
    previous_level = logger.level
    handler = logging.FileHandler(tmp_path / 'controller.log')
    handler.setFormatter(logging.Formatter('%(message)s'))
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        handler.close()
