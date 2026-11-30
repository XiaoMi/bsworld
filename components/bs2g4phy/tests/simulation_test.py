# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

import asyncio
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from bs2g4phy import ChannelAttenuation, PhySimulation, StaticAttenuation
from bs2g4phy.interference import (
    BurstInterference,
    PlaybackInterference,
    WlanInterference,
)


@pytest.fixture
def native_build(tmp_path):
    build = tmp_path / 'build'
    (build / 'bin').mkdir(parents=True)
    (build / 'bin' / 'bs_2G4_phy_v1').touch(mode=0o755)
    (build / 'lib').mkdir()
    for name in ('Modem_BLE_simple', 'Channel_NtNcable', 'Channel_multiatt'):
        (build / 'lib' / f'lib_2G4{name}.so').touch()
    return build


@pytest.fixture
def simulation(tmp_path, native_build, monkeypatch):
    monkeypatch.setattr("bs2g4phy.device.simulation_root", lambda: tmp_path / "state")
    return PhySimulation(
        'sim',
        directory=native_build,
        log_dir=tmp_path / 'log',
    )


@pytest.mark.parametrize('clock_close_fails', [False, True])
async def test_native_startup_and_cleanup_follow_participant_order(
    simulation, native_build, monkeypatch, clock_close_fails
):
    assert simulation.add_interference(BurstInterference(2402)) == 0
    clock = simulation.add_clock()
    assert simulation.clock_dev_id == 1
    assert simulation.add_device().dev_id == 2
    jammer = native_build / 'bin' / 'bs_device_2G4_burst_interf'
    jammer.touch(mode=0o755)
    simulation.configure_channel(
        ChannelAttenuation(
            default_attenuation_db=45, static_paths=[StaticAttenuation(0, 2, 58)]
        )
    )
    events = []
    connected = asyncio.Event()
    phy = Mock(returncode=0)
    phy.poll.side_effect = lambda: 0 if 'clock closed' in events else None
    interferer = Mock()
    interferer.poll.return_value = None

    def spawn(args, *, cwd, **options):
        assert cwd == native_build / 'bin'
        if args[0] == jammer:
            assert '-d=0' in args
            events.append('interferer started')
            return interferer
        assert '-D=3' in args
        assert '-at=45' in args
        matrix_arg = next(arg for arg in args[1:] if arg.startswith('-file='))
        assert matrix_arg.startswith(f'-file={simulation.log_dir}/')
        (simulation.state_dir / '2G4.phy.lock').touch()
        return phy

    async def connect():
        assert events == ['interferer started']
        for device in (0, 1):
            (simulation.state_dir / f'2G4.d{device}.lock').touch()
        events.append('connected')
        connected.set()

    async def synchronize_clock():
        assert events == ['interferer started', 'connected']
        assert (simulation.state_dir / '2G4.d2.lock').is_file()
        events.append('first grant')

    def close_clock():
        interferer.wait.assert_called_once()
        assert simulation.state_dir.is_dir()
        events.append('clock closed')
        if clock_close_fails:
            raise OSError('clock close failed')

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    monkeypatch.setattr(clock, 'connect', connect)
    monkeypatch.setattr(clock, 'synchronize', synchronize_clock)
    monkeypatch.setattr(clock, 'close', close_clock)

    outcome = (
        pytest.raises(OSError, match='clock close failed')
        if clock_close_fails
        else nullcontext()
    )
    with outcome:
        async with simulation:
            with pytest.raises(RuntimeError, match='layout is frozen'):
                simulation.add_device()
            await asyncio.wait_for(connected.wait(), timeout=1)
            (simulation.state_dir / '2G4.d2.lock').touch()
            assert await simulation.synchronize() is clock
            with pytest.raises(RuntimeError, match='already requested'):
                await simulation.synchronize()

    assert events == ['interferer started', 'connected', 'first grant', 'clock closed']
    interferer.kill.assert_called_once()
    interferer.wait.assert_called_once()
    assert not simulation.state_dir.exists()


@pytest.mark.parametrize(
    'source, binary',
    [
        (BurstInterference(2402), 'bs_device_2G4_burst_interf'),
        (WlanInterference(channel=6), 'bs_device_2G4_WLAN_actmod'),
        (PlaybackInterference('capture'), 'bs_device_2G4_playbackv2'),
    ],
)
async def test_only_declared_interference_binaries_are_required(
    simulation, native_build, source, binary, monkeypatch
):
    simulation.add_interference(source)
    spawn = Mock()
    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)

    with pytest.raises(ValueError, match=binary):
        async with simulation:
            pytest.fail('native prerequisites are missing')

    spawn.assert_not_called()
    assert not simulation.state_dir.exists()


async def test_existing_simulation_state_is_preserved(simulation):
    simulation.add_device()
    simulation.state_dir.mkdir(parents=True)
    owner = simulation.state_dir / 'owner'
    owner.touch()

    with pytest.raises(FileExistsError):
        async with simulation:
            pytest.fail('native state belongs to another simulation')

    assert owner.is_file()


async def test_relative_rf_inputs_are_resolved_before_spawning(
    simulation, native_build, monkeypatch, tmp_path
):
    caller = tmp_path / 'caller'
    caller.mkdir()
    monkeypatch.chdir(caller)
    playback = native_build / 'bin' / 'bs_device_2G4_playbackv2'
    playback.touch(mode=0o755)
    simulation.add_interference(PlaybackInterference(Path('recording/capture')))
    simulation.configure_channel(
        ChannelAttenuation(matrix_file=Path('attenuation.txt'))
    )

    commands = []

    def spawn(args, *, cwd, **options):
        assert cwd == native_build / 'bin'
        commands.append(args)
        (simulation.state_dir / '2G4.phy.lock').touch()
        return Mock(returncode=0, **{'poll.return_value': 0})

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    async with simulation:
        pass

    phy, interferer = commands
    assert f'-file={caller / "attenuation.txt"}' in phy
    assert f'-inputf={caller / "recording/capture"}' in interferer


async def test_phy_exit_during_clock_registration_cancels_connection(
    simulation, monkeypatch
):
    clock = simulation.add_clock()
    connecting = asyncio.Event()
    cancelled = asyncio.Event()
    process = Mock()
    process.poll.side_effect = lambda: 1 if connecting.is_set() else None

    def spawn(*args, **kwargs):
        (simulation.state_dir / '2G4.phy.lock').touch()
        return process

    async def connect():
        connecting.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    monkeypatch.setattr(clock, 'connect', connect)
    synchronize_clock = AsyncMock()
    monkeypatch.setattr(clock, 'synchronize', synchronize_clock)

    with pytest.raises(RuntimeError, match='PHY exited before clock connection'):
        async with simulation:
            await simulation.synchronize()

    assert cancelled.is_set()
    synchronize_clock.assert_not_awaited()
    assert not simulation.state_dir.exists()
