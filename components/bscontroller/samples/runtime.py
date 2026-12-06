# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Start a BabbleSim PHY and run a Bumble Host program on each Controller.

Each Host works like a device of its own. Its program runs in its
Controller's thread as ``program(device, addresses)``: ``device`` is its
Bumble ``Device``, ``addresses`` maps each device name to its public address,
and the devices work together only over the air. The launcher starts every
program at once and prints what each returns.
"""

import argparse
import asyncio
import json
import sys
import uuid
from contextlib import AsyncExitStack, ExitStack
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from bs2g4phy import ChannelAttenuation, PhySimulation
from bumble.device import Device
from bumble.hci import Address
from bumble.host import Host as BumbleHost

from bscontroller import EllisysCapture, RadioController, RadioSession


async def _power_on(name, controller):
    port = await controller.host_port()
    host = BumbleHost()
    device = Device(name=name, address=Address(controller.public_address), host=host)
    connection = port.attach(host)
    host.set_packet_sink(connection)
    try:
        await device.power_on()
    except BaseException:
        connection.close()
        raise
    return device, connection


async def _power_off(device, connection):
    try:
        await device.power_off()
    finally:
        connection.close()


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('must be positive')
    return number


def argument_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('--bsim-dir', type=Path, help='BabbleSim build (BSIM_OUT_PATH)')
    parser.add_argument(
        '--log-dir', type=Path, help='retain PHY logs, HCI and RF captures'
    )
    parser.add_argument(
        '--timeout',
        type=positive_int,
        default=30,
        help='simulation seconds, including Host initialization',
    )
    return parser


def _run(programs, args, sim_id, log_dir, capture):
    controllers = [
        RadioController(
            name,
            f'F0:F1:F2:{index >> 16 & 255:02X}:'
            f'{index >> 8 & 255:02X}:{index & 255:02X}',
            hci_snoop_file=log_dir / f'{name}.snoop',
            rf_pcap_file=log_dir / f'{name}.pcapng' if capture else None,
            ellisys_capture=capture,
        )
        for index, name in enumerate(programs, 1)
    ]
    simulation = PhySimulation(
        sim_id,
        directory=args.bsim_dir,
        log_dir=log_dir,
        channel=ChannelAttenuation(default_attenuation_db=45),
    )
    session = RadioSession(simulation, controllers)
    if capture:
        devices_info = [
            {
                'dev_id': endpoint.dev_id,
                'name': name,
                'address': controller.public_address,
                'hci': f'{name}.snoop',
                'radio': f'{name}.pcapng',
            }
            for name, (endpoint, controller) in zip(programs, session.controllers)
        ]
        (log_dir / 'devices.json').write_text(
            json.dumps(
                {
                    'sim_id': sim_id,
                    'clock_dev_id': session.clock.dev_id,
                    'devices': devices_info,
                },
                indent=2,
            )
            + '\n'
        )
    with session:
        session.run(partial(_main, programs, controllers, args, log_dir, capture))


async def _main(programs, controllers, args, log_dir, capture):
    addresses = {
        name: Address(controller.public_address, Address.PUBLIC_DEVICE_ADDRESS)
        for name, controller in zip(programs, controllers)
    }
    async with AsyncExitStack() as stack, asyncio.timeout(args.timeout):
        devices = []
        for name, controller in zip(programs, controllers):
            device, connection = await controller.call(_power_on, name, controller)
            stack.push_async_callback(controller.call, _power_off, device, connection)
            devices.append(device)
        calls = [
            controller.call(program, device, addresses)
            for program, controller, device in zip(
                programs.values(), controllers, devices
            )
        ]
        try:
            results = await asyncio.gather(*calls)
        finally:
            # A failed program ends the others before their Devices power off.
            for call in calls:
                call.cancel()
    result = {
        name: value for name, value in zip(programs, results) if value is not None
    }
    if capture:
        (log_dir / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, sort_keys=True))


def run(programs, args):
    """Run each Host's program, ``{name: program}``, on actual radios; clean up
    on failure."""
    sim_id = f'bscontroller_{Path(sys.argv[0]).stem}_{uuid.uuid4().hex[:12]}'
    with ExitStack() as resources:
        temporary = Path(
            resources.enter_context(TemporaryDirectory(prefix='bsc-sample-'))
        )
        log_dir = args.log_dir / sim_id if args.log_dir else temporary
        log_dir.mkdir(parents=True, exist_ok=True)
        capture = (
            resources.enter_context(EllisysCapture(log_dir / 'ellisys.bttrp'))
            if args.log_dir
            else None
        )
        _run(programs, args, sim_id, log_dir, capture)
        if args.log_dir:
            print(f'Logs: {log_dir}')


def main(programs, description):
    run(programs, argument_parser(description).parse_args())
