# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

import threading
from pathlib import Path
from unittest.mock import Mock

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


def test_native_startup_and_cleanup_follow_participant_order(
    simulation, native_build, monkeypatch
):
    assert simulation.add_interference(BurstInterference(2402)) == 0
    assert simulation.add_device().dev_id == 1
    assert simulation.add_device().dev_id == 2
    jammer = native_build / 'bin' / 'bs_device_2G4_burst_interf'
    jammer.touch(mode=0o755)
    simulation.configure_channel(
        ChannelAttenuation(
            default_attenuation_db=45, static_paths=[StaticAttenuation(0, 2, 58)]
        )
    )
    events = []
    phy = Mock(returncode=0)
    phy.poll.side_effect = lambda: 0 if 'participants left' in events else None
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

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)

    with simulation:
        # Native participants join before the caller connects its own.
        assert events == ['interferer started']
        with pytest.raises(RuntimeError, match='layout is frozen'):
            simulation.add_device()
        for dev_id in (0, 1):
            (simulation.state_dir / f'2G4.d{dev_id}.lock').touch()
        late = threading.Timer(0.05, (simulation.state_dir / '2G4.d2.lock').touch)
        late.start()
        simulation.synchronize()
        assert (simulation.state_dir / '2G4.d2.lock').is_file()
        late.join()
        events.append('participants left')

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
def test_only_declared_interference_binaries_are_required(
    simulation, native_build, source, binary, monkeypatch
):
    simulation.add_interference(source)
    spawn = Mock()
    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)

    with pytest.raises(ValueError, match=binary):
        with simulation:
            pytest.fail('native prerequisites are missing')

    spawn.assert_not_called()
    assert not simulation.state_dir.exists()


def test_existing_simulation_state_is_preserved(simulation):
    simulation.add_device()
    simulation.state_dir.mkdir(parents=True)
    owner = simulation.state_dir / 'owner'
    owner.touch()

    with pytest.raises(FileExistsError):
        with simulation:
            pytest.fail('native state belongs to another simulation')

    assert owner.is_file()


def test_relative_rf_inputs_are_resolved_before_spawning(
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
    with simulation:
        pass

    phy, interferer = commands
    assert f'-file={caller / "attenuation.txt"}' in phy
    assert f'-inputf={caller / "recording/capture"}' in interferer


def test_phy_exit_during_device_registration_is_reported(simulation, monkeypatch):
    simulation.add_device()
    process = Mock()
    process.poll.return_value = None

    def spawn(*args, **kwargs):
        (simulation.state_dir / '2G4.phy.lock').touch()
        return process

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)

    with pytest.raises(RuntimeError, match='PHY exited before device registration'):
        with simulation:
            process.poll.return_value = 1
            simulation.synchronize()

    assert not simulation.state_dir.exists()


def test_preflight_validation_failure_does_not_freeze_simulation(
    simulation, native_build, monkeypatch
):
    # Entering with no devices fails pre-flight without freezing the layout.
    with pytest.raises(ValueError, match='device'):
        with simulation:
            pytest.fail('should fail before starting')

    simulation.add_device()
    # Invalid channel endpoint also fails pre-flight and allows correction.
    simulation.configure_channel(
        ChannelAttenuation(static_paths=[StaticAttenuation(0, 1, 50)])
    )
    with pytest.raises(ValueError, match='attenuation endpoint'):
        with simulation:
            pytest.fail('should fail on out-of-range endpoint')

    simulation.add_device()
    process = Mock(returncode=0, **{'poll.return_value': 0})

    def spawn(*args, **kwargs):
        (simulation.state_dir / '2G4.phy.lock').touch()
        return process

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    with simulation:
        assert simulation.results_dir == native_build / 'results' / 'sim'


def test_synchronize_reports_interference_nonzero_exit_immediately(
    simulation, native_build, monkeypatch
):
    playback = native_build / 'bin' / 'bs_device_2G4_playbackv2'
    playback.touch(mode=0o755)
    simulation.add_device()
    simulation.add_interference(PlaybackInterference('missing'))
    phy = Mock(returncode=0)
    phy.poll.return_value = None
    interferer = Mock()
    interferer.poll.return_value = 255

    def spawn(args, *, cwd, **options):
        if args[0] == playback:
            return interferer
        (simulation.state_dir / '2G4.phy.lock').touch()
        return phy

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    with pytest.raises(
        RuntimeError,
        match=r'interference device 1 exited with status 255.*interf_1\.log',
    ):
        with simulation:
            (simulation.state_dir / '2G4.d0.lock').touch()
            simulation.synchronize()


def test_synchronize_distinguishes_clean_completion_from_unregistered_zero_exit(
    simulation, native_build, monkeypatch
):
    wlan = native_build / 'bin' / 'bs_device_2G4_WLAN_actmod'
    wlan.touch(mode=0o755)
    simulation.add_device()
    simulation.add_interference(WlanInterference(channel=6, windows=[(1, 8000)]))
    phy = Mock(returncode=0)
    phy.poll.return_value = None
    interferer = Mock()
    interferer.poll.return_value = 0

    def spawn(args, *, cwd, **options):
        if args[0] == wlan:
            return interferer
        (simulation.state_dir / '2G4.phy.lock').touch()
        return phy

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    # FIFOs still present -> PHY is still blocked waiting -> must fail fast.
    with pytest.raises(
        RuntimeError, match='interference device 1 exited with status 0'
    ):
        with simulation:
            (simulation.state_dir / '2G4.d0.lock').touch()
            (simulation.state_dir / '2G4.d1.dtp').touch()
            simulation.synchronize()

    # No FIFOs left -> device registered and disconnected cleanly -> succeeds.
    sim2 = PhySimulation(
        'sim_clean', directory=native_build, log_dir=simulation.log_dir / 'clean'
    )
    sim2.add_device()
    sim2.add_interference(WlanInterference(channel=6, windows=[(1, 8000)]))

    def spawn2(args, *, cwd, **options):
        if args[0] == wlan:
            return interferer
        (sim2.state_dir / '2G4.phy.lock').touch()
        return phy

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn2)
    with sim2:
        (sim2.state_dir / '2G4.d0.lock').touch()
        sim2.synchronize()


def test_owns_endpoint_distinguishes_same_sim_id_instances(tmp_path, native_build):
    first = PhySimulation('same_id', directory=native_build, log_dir=tmp_path / 'a')
    second = PhySimulation('same_id', directory=native_build, log_dir=tmp_path / 'b')
    ep_a = first.add_device()
    ep_b = second.add_device()

    assert first.owns_endpoint(ep_a)
    assert not second.owns_endpoint(ep_a)
    assert second.owns_endpoint(ep_b)
    assert not first.owns_endpoint(ep_b)


def test_synchronize_rejects_nonzero_exit_even_with_leftover_lock(
    simulation, native_build, monkeypatch
):
    playback = native_build / 'bin' / 'bs_device_2G4_playbackv2'
    playback.touch(mode=0o755)
    simulation.add_device()
    simulation.add_interference(PlaybackInterference('broken'))
    phy = Mock(returncode=0)
    phy.poll.return_value = None
    interferer = Mock()
    interferer.poll.return_value = 255

    def spawn(args, *, cwd, **options):
        if args[0] == playback:
            return interferer
        (simulation.state_dir / '2G4.phy.lock').touch()
        return phy

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    with pytest.raises(RuntimeError, match='exited with status 255'):
        with simulation:
            (simulation.state_dir / '2G4.d0.lock').touch()
            # Leftover lock must not hide a non-zero exit code.
            (simulation.state_dir / '2G4.d1.lock').touch()
            simulation.synchronize()


def test_synchronize_confirms_many_short_lived_interferers_in_constant_time(
    tmp_path, native_build, monkeypatch
):
    wlan = native_build / 'bin' / 'bs_device_2G4_WLAN_actmod'
    wlan.touch(mode=0o755)
    monkeypatch.setattr('bs2g4phy.device.simulation_root', lambda: tmp_path / 'state')
    sim = PhySimulation('many_short', directory=native_build, log_dir=tmp_path / 'log')
    sim.add_device()
    for _ in range(100):
        sim.add_interference(WlanInterference(channel=6, windows=[(1, 8000)]))

    phy = Mock(returncode=0)
    phy.poll.return_value = None
    interferer = Mock()
    interferer.poll.return_value = 0

    def spawn(args, *, cwd, **options):
        if args[0] == wlan:
            return interferer
        (sim.state_dir / '2G4.phy.lock').touch()
        return phy

    clock = [0.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    monkeypatch.setattr('bs2g4phy.simulation.time.monotonic', fake_monotonic)
    monkeypatch.setattr('bs2g4phy.simulation.time.sleep', fake_sleep)

    with sim:
        (sim.state_dir / '2G4.d0.lock').touch()
        sim.synchronize()

    assert clock[0] < 0.1


def test_synchronize_confirms_lower_zero_exit_immediately_when_later_device_active(
    tmp_path, native_build, monkeypatch
):
    wlan = native_build / 'bin' / 'bs_device_2G4_WLAN_actmod'
    wlan.touch(mode=0o755)
    monkeypatch.setattr('bs2g4phy.device.simulation_root', lambda: tmp_path / 'state')
    sim = PhySimulation('ordered', directory=native_build, log_dir=tmp_path / 'log')
    sim.add_interference(WlanInterference(channel=6, windows=[(1, 8000)]))
    sim.add_device()

    phy = Mock(returncode=0)
    phy.poll.return_value = None
    interferer = Mock()
    interferer.poll.return_value = 0

    def spawn(args, *, cwd, **options):
        if args[0] == wlan:
            return interferer
        (sim.state_dir / '2G4.phy.lock').touch()
        return phy

    sleeps: list[float] = []
    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    monkeypatch.setattr('bs2g4phy.simulation.time.sleep', sleeps.append)

    with sim:
        # Later device 1 is locked, proving the PHY already moved past device 0.
        (sim.state_dir / '2G4.d1.lock').touch()
        sim.synchronize()

    assert sleeps == []
