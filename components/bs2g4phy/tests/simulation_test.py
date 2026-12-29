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


def test_owns_endpoint_distinguishes_same_sim_id_instances(tmp_path, native_build):
    first = PhySimulation('same_id', directory=native_build, log_dir=tmp_path / 'a')
    second = PhySimulation('same_id', directory=native_build, log_dir=tmp_path / 'b')
    ep_a = first.add_device()
    ep_b = second.add_device()

    assert first.owns_endpoint(ep_a)
    assert not second.owns_endpoint(ep_a)
    assert second.owns_endpoint(ep_b)
    assert not first.owns_endpoint(ep_b)


@pytest.fixture
def wlan_process(simulation, native_build, monkeypatch):
    wlan = native_build / 'bin' / 'bs_device_2G4_WLAN_actmod'
    wlan.touch(mode=0o755)
    phy = Mock(returncode=0)
    phy.poll.return_value = None
    child = Mock()
    child.poll.return_value = None

    def spawn(args, **kwargs):
        if args[0] == wlan:
            return child
        (simulation.state_dir / '2G4.phy.lock').touch()
        return phy

    monkeypatch.setattr('bs2g4phy.process.subprocess.Popen', spawn)
    return child


@pytest.mark.parametrize('leftover_lock', [False, True])
def test_interference_failure_during_registration(
    simulation, wlan_process, leftover_lock
):
    simulation.add_device()
    simulation.add_interference(WlanInterference(channel=6))
    wlan_process.poll.return_value = 255
    with simulation:
        (simulation.state_dir / '2G4.d0.lock').touch()
        if leftover_lock:
            (simulation.state_dir / '2G4.d1.lock').touch()
        with pytest.raises(
            RuntimeError,
            match=r'interference device 1 exited with status 255.*interf_1\.log',
        ):
            simulation.synchronize()


def test_interference_failure_while_another_device_is_joining(
    simulation, wlan_process, monkeypatch
):
    simulation.add_interference(WlanInterference(channel=6))
    simulation.add_device()

    def join_last_device(_seconds):
        wlan_process.poll.return_value = 255
        (simulation.state_dir / '2G4.d1.lock').touch()

    monkeypatch.setattr('bs2g4phy.simulation.time.sleep', join_last_device)
    with simulation:
        (simulation.state_dir / '2G4.d0.lock').touch()
        with pytest.raises(
            RuntimeError, match='interference device 0 exited with status 255'
        ):
            simulation.synchronize()


@pytest.mark.parametrize('suffix', ['dtp', 'ptd'])
def test_later_device_lock_cannot_confirm_an_earlier_exit(
    simulation, wlan_process, suffix
):
    simulation.add_interference(WlanInterference(channel=6))
    simulation.add_device()
    wlan_process.poll.return_value = 0
    with simulation:
        (simulation.state_dir / f'2G4.d0.{suffix}').touch()
        (simulation.state_dir / '2G4.d1.lock').touch()
        with pytest.raises(
            RuntimeError, match='interference device 0 exited with status 0'
        ):
            simulation.synchronize()


def test_short_lived_interferers_need_only_linear_path_checks(
    simulation, wlan_process, monkeypatch
):
    count = 100
    simulation.add_device()
    for _ in range(count):
        simulation.add_interference(WlanInterference(channel=6, windows=[(1, 8000)]))
    wlan_process.poll.return_value = 0

    checks = 0
    exists = Path.exists

    def count_checks(path):
        nonlocal checks
        checks += 1
        return exists(path)

    with simulation:
        (simulation.state_dir / '2G4.d0.lock').touch()
        with monkeypatch.context() as patch:
            patch.setattr(Path, 'exists', count_checks)
            patch.setattr(
                'bs2g4phy.simulation.time.sleep',
                lambda _: pytest.fail('unexpected wait'),
            )
            simulation.synchronize()

    # Allow one lock and both FIFO paths per participant, with no pairwise scans.
    assert checks <= 3 * (count + 1)
