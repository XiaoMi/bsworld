# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Frame exchanges between Python devices on a real BabbleSim PHY."""

import pytest
from phy_helpers import (
    ADDRESS,
    FREQUENCY_MHZ,
    IO_TIMEOUT_SECONDS,
    TIMING_US,
    frame_end_us,
    new_sim_id,
    receive,
    run_devices,
    running_phy,
    transmit,
    wait,
)

from bs2g4phy import (
    ChannelAttenuation,
    Modulation,
    PhySimulation,
    RxStatus,
    StaticAttenuation,
    find_phy,
    missing_outputs,
)
from bs2g4phy.ble import receive_coded, transmit_coded
from bs2g4phy.interference import BurstInterference, interference_binary

FRAME = bytes(range(10))


@pytest.mark.parametrize('modulation', [Modulation.LE_1M, Modulation.LE_2M])
def test_frame_arrives_with_its_phy_timestamps(tmp_path, modulation) -> None:
    address_us, _ = TIMING_US[modulation]
    end_us = frame_end_us(FRAME, 100, modulation)
    addresses = []

    with running_phy(tmp_path) as (tx, rx):
        last_tx_us, reception = run_devices(
            (tx, transmit(tx, FRAME, start_us=100, modulation=modulation)),
            (
                rx,
                receive(
                    rx,
                    start_us=1,
                    until_us=300,
                    modulation=modulation,
                    on_address=addresses.append,
                ),
            ),
        )

    assert last_tx_us == end_us - 1
    assert reception.status == RxStatus.OK
    assert reception.packet == FRAME and reception.size == len(FRAME)
    assert reception.address_us == 100 + address_us - 1
    assert addresses == [reception.address_us]
    assert reception.last_us == end_us - 1
    # 0 dBm through the default 60 dB NtNcable path, with modem noise.
    assert -70 < reception.rssi_dbm < -50


def test_search_without_a_frame_ends_at_its_window_with_no_sync(tmp_path) -> None:
    with running_phy(tmp_path, devices=1) as (rx,):
        (reception,) = run_devices((rx, receive(rx, start_us=1, until_us=500)))

    assert reception.status == RxStatus.NO_SYNC
    assert not reception.has_frame
    assert reception.last_us == 500


def test_frame_outside_the_size_range_is_stopped_and_the_device_goes_on(
    tmp_path,
) -> None:
    async def reject_then_wait(rx):
        rejected = await receive(rx, start_us=1, until_us=300, packet_size=(1, 5))
        return rejected, await wait(rx, 2_000)

    with running_phy(tmp_path) as (tx, rx):
        _, (rejected, granted_us) = run_devices(
            (tx, transmit(tx, FRAME, start_us=100)), (rx, reject_then_wait(rx))
        )

    assert rejected.status == RxStatus.IN_PROGRESS
    assert rejected.size == len(FRAME) and rejected.packet == b''
    assert granted_us == 2_000


@pytest.mark.parametrize('coding', [2, 8])
def test_coded_frame_arrives_at_its_coding(tmp_path, coding) -> None:
    # FEC block 1 at S=8, then the frame and TERM2 at the selected coding.
    fec1_end_us = 100 + 376
    end_us = fec1_end_us + (len(FRAME) * 8 + 3) * coding
    tx_times, rx_times = [], []

    async def send(tx):
        async with tx.request(timeout=IO_TIMEOUT_SECONDS):
            await transmit_coded(
                tx,
                FRAME,
                start_us=100,
                fec1_end_us=fec1_end_us,
                end_us=end_us,
                address=ADDRESS,
                frequency_mhz=FREQUENCY_MHZ,
                coding=coding,
                power_dbm=0,
                on_time=tx_times.append,
            )

    async def search(rx):
        async with rx.request(timeout=IO_TIMEOUT_SECONDS):
            return await receive_coded(
                rx,
                start_us=1,
                until_us=600,
                deadline_us=end_us + 100,
                address=ADDRESS,
                frequency_mhz=FREQUENCY_MHZ,
                sync_us=336,
                header_us=16,
                packet_size=(len(FRAME), len(FRAME)),
                on_time=rx_times.append,
            )

    with running_phy(tmp_path) as (tx, rx):
        _, (reception, received_coding) = run_devices((tx, send(tx)), (rx, search(rx)))

    assert received_coding == coding
    assert reception.status == RxStatus.OK and reception.packet == FRAME
    assert reception.address_us == 100 + 336 - 1
    assert tx_times == rx_times == [fec1_end_us - 1, end_us - 1]


def test_path_attenuation_sets_the_received_power(tmp_path) -> None:
    channel = ChannelAttenuation(
        default_attenuation_db=60,
        static_paths=[
            StaticAttenuation(tx=0, rx=1, attenuation_db=30),
            StaticAttenuation(tx=0, rx=2, attenuation_db=85),
        ],
    )
    simulation = PhySimulation(new_sim_id(), log_dir=tmp_path, channel=channel)

    with running_phy(tmp_path, simulation, devices=3) as (tx, near, far):
        _, near_rx, far_rx = run_devices(
            (tx, transmit(tx, FRAME, start_us=100)),
            (near, receive(near, start_us=1, until_us=300)),
            (far, receive(far, start_us=1, until_us=300)),
        )

    assert near_rx.crc_ok and -40 < near_rx.rssi_dbm < -20
    assert far_rx.crc_ok and -95 < far_rx.rssi_dbm < -75


def test_burst_interference_corrupts_the_frame_in_its_window(tmp_path) -> None:
    bin_dir = find_phy().parent
    source = BurstInterference(
        center_freq_mhz=FREQUENCY_MHZ, power_dbm=20, windows=[(1, 400)]
    )
    interferer = interference_binary(source, bin_dir).relative_to(bin_dir.parent)
    if missing_outputs(bin_dir.parent, [interferer.as_posix()]):
        pytest.skip('the BabbleSim burst interferer is not built')
    simulation = PhySimulation(new_sim_id(), log_dir=tmp_path, crc_error_data=True)
    simulation.add_interference(source)

    async def send_twice(tx):
        await transmit(tx, FRAME, start_us=100)
        await transmit(tx, FRAME, start_us=500)

    async def receive_twice(rx):
        jammed = await receive(rx, start_us=1, until_us=300)
        clear = await receive(rx, start_us=jammed.last_us + 1, until_us=800)
        return jammed, clear

    with running_phy(tmp_path, simulation) as (tx, rx):
        _, (jammed, clear) = run_devices((tx, send_twice(tx)), (rx, receive_twice(rx)))

    assert not jammed.crc_ok
    assert clear.crc_ok and clear.packet == FRAME
