# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import asyncio
import os
import socket
import struct
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zlib import crc32

import pytest
from bsuml import timetravel

from bsworld.errors import BSWorldSetupError
from bsworld.remote import submit
from bsworld.topology import BluetoothTopology
from bsworld.uml import guest as guest_module
from bsworld.uml.guest import GuestRuntime, UmlGuest
from bsworld.uml.scheduler import TimeTravelScheduler

LINK = SimpleNamespace(
    attach=lambda sink: SimpleNamespace(
        close=lambda: None, on_packet=lambda packet: None
    )
)


@contextmanager
def booted(guest):
    """Run a guest on the test's loop, as its Controller's loop would."""
    guest.boot(LINK)
    try:
        yield guest
    except BaseException as error:
        guest.close(error)
        raise
    else:
        guest.close()


def run_on_test_loop(monkeypatch):
    """Make every Controller's loop the running loop, at simulation time 0."""
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "now_us", 0, raising=False)


@pytest.fixture
async def model_guest(tmp_path, unit_env, monkeypatch):
    start = datetime.fromisoformat("2026-12-12T09:30:00+08:00")
    topo = BluetoothTopology(
        replace(unit_env, wall_clock_start=start), "sim", tmp_path / "log"
    )
    controller = topo.add_controller()
    run_on_test_loop(monkeypatch)
    events = []
    proc = SimpleNamespace(alive=lambda: True)

    class Scheduler(TimeTravelScheduler):
        def start(self):
            events.append("schedule")
            super().start()

        def stop(self):
            events.append("unschedule")
            super().stop()

    class Calendar:
        request_ns = next_ns = None
        has_guest_input = False

        def __init__(self, path, *, on_failure, wall_clock_start):
            self.path = path
            self.on_failure = on_failure
            self.wall_clock_start = wall_clock_start

        def listen(self):
            events.append("listen")

        def connect(self, loop, *, now_ns, alive, devices, on_ready):
            assert loop is asyncio.get_running_loop() and now_ns() == 0
            events.append("connect")

        def devices_changed(self):
            events.append("input ready")

        def close(self):
            events.append("close calendar")

    class Devices:
        read_fds = ()
        transport_read_fds = ()
        write_fds = ()
        has_input = False
        has_notifications = False
        notifications_pending = False

        def __init__(self, state_dir, name, link, log, *, on_input, on_failure):
            assert link is LINK
            self.arguments = (
                f"virtio_uml.device={name}.bt:40",
                f"virtio_uml.device={name}.con:3",
            )

        def listen(self):
            events.append("listen devices")

        def write_console(self, payload):
            events.append(payload)

        def service(self, readable, writable):
            pass

        def close(self):
            events.append("close devices")

    def spawn(name, command, **options):
        assert f"virtio_uml.device=uml-{controller.controller_dev_id}.bt:40" in command
        assert f"virtio_uml.device=uml-{controller.controller_dev_id}.con:3" in command
        events.append("spawn")
        return proc

    def stop(process):
        assert process is proc
        events.append("stop process")

    monkeypatch.setattr(guest_module, "TimeTravelCalendar", Calendar)
    monkeypatch.setattr(guest_module, "GuestVirtio", Devices)
    monkeypatch.setattr(guest_module, "TimeTravelScheduler", Scheduler)
    monkeypatch.setattr(topo.pm, "spawn", spawn)
    monkeypatch.setattr(topo.pm, "stop", stop)
    guest = UmlGuest(
        topo,
        controller,
        kernel=tmp_path / "linux",
        init="/init",
        label="g",
    )._runtime
    yield guest, events, Calendar
    await topo.stop()


async def test_guest_passes_label_derived_seed(model_guest, monkeypatch) -> None:
    guest, _, _ = model_guest
    monkeypatch.setenv("UML_RANDOM_SEED", "0")
    monkeypatch.delenv("LD_PRELOAD", raising=False)
    spawn = Mock(wraps=guest.processes.spawn)
    monkeypatch.setattr(guest.processes, "spawn", spawn)

    with booted(guest):
        env = spawn.call_args.kwargs["env"]

    assert env["UML_RANDOM_SEED"] == str(crc32(guest.label.encode()))
    assert "LD_PRELOAD" not in env
    assert os.environ["UML_RANDOM_SEED"] == "0"


async def test_guest_uses_the_topologys_wall_clock_start(model_guest, monkeypatch):
    guest, _, _ = model_guest
    monkeypatch.setenv("BSWORLD_START_TIME", "2026-01-01T00:00:00Z")

    with booted(guest):
        assert (
            guest._calendar.wall_clock_start.isoformat() == "2026-12-12T09:30:00+08:00"
        )


async def test_guest_stops_process_before_closing_calendar(model_guest) -> None:
    guest, events, _ = model_guest

    with booted(guest):
        assert events == ["listen", "listen devices", "spawn", "connect", "schedule"]
        capture = guest._pipe

    assert events[5:] == [
        "stop process",
        "unschedule",
        "close calendar",
        "close devices",
    ]
    assert capture.read_fd is None
    guest.send_shell(["echo closed"])
    with pytest.raises(RuntimeError, match="shell input is not available"):
        guest._raise_shell_error()


async def test_guest_routes_shell_input_to_virtio(model_guest) -> None:
    guest, events, _ = model_guest

    with booted(guest):
        guest.send_shell(("echo first", "echo second"))

        assert events[-2:] == [b"echo first\necho second\n", "input ready"]


async def test_failed_console_input_is_raised_by_the_next_wait(model_guest) -> None:
    guest, _, _ = model_guest

    def closed_console(payload):
        raise BrokenPipeError("console closed")

    with booted(guest):
        guest._devices.write_console = closed_console
        guest.send_shell(["echo lost"])
        with pytest.raises(RuntimeError, match="shell input is closed"):
            await guest.wait_log("never", timeout=1)


async def test_guest_rolls_back_a_spawned_process_after_handshake_failure(
    model_guest, monkeypatch
) -> None:
    guest, events, calendar = model_guest

    def fail_connect(*args, **kwargs):
        raise TimeoutError("handshake did not complete")

    monkeypatch.setattr(calendar, "connect", fail_connect)

    with pytest.raises(TimeoutError, match="handshake did not complete"):
        guest.boot(LINK)

    assert events == [
        "listen",
        "listen devices",
        "spawn",
        "stop process",
        "unschedule",
        "close calendar",
        "close devices",
    ]
    assert list(guest.log_dir.rglob("*.fifo")) == []


async def test_guest_context_reports_unconsumed_calendar_failure(model_guest) -> None:
    guest, _, _ = model_guest

    with pytest.raises(TimeoutError, match="Guest did not yield"):
        with booted(guest):
            guest._calendar.on_failure(TimeoutError("Guest did not yield"))

    guest.close()


async def test_guest_context_reports_exit_before_calendar_callback(model_guest) -> None:
    guest, _, _ = model_guest

    with pytest.raises(EOFError, match="UML guest exited unexpectedly"):
        with booted(guest):
            guest._proc.alive = lambda: False


async def test_guest_context_preserves_body_failure(model_guest) -> None:
    guest, _, _ = model_guest

    with pytest.raises(AssertionError, match="original assertion") as exc_info:
        with booted(guest):
            guest._calendar.on_failure(TimeoutError("Guest did not yield"))
            raise AssertionError("original assertion")

    assert any("Guest did not yield" in note for note in exc_info.value.__notes__)


async def test_guest_reports_a_calendar_socket_failure_once(
    model_guest, monkeypatch
) -> None:
    guest, _, _ = model_guest
    monkeypatch.setattr(
        guest_module, "TimeTravelCalendar", timetravel.TimeTravelCalendar
    )
    monkeypatch.setattr(timetravel, "UML_TIMEOUT", 1)
    spawn = guest.processes.spawn

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(1)

        def connect_peer(name, command, *, cwd, **options):
            prefix = "time-travel=ext:"
            path = next(
                value.removeprefix(prefix)
                for value in map(str, command)
                if value.startswith(prefix)
            )
            peer.connect(str(cwd / path))
            # UML time-travel wire frame: op=WAIT(3), seq=1, time_ns=0.
            peer.sendall(struct.pack("=IIQ", 3, 1, 0))
            return spawn(name, command, cwd=cwd, **options)

        monkeypatch.setattr(guest.processes, "spawn", connect_peer)

        with booted(guest):
            result = asyncio.create_task(guest.wait_log("ready", timeout=1))
            await asyncio.sleep(0)
            peer.shutdown(socket.SHUT_WR)

            with pytest.raises(EOFError, match="UML guest exited while waiting"):
                await result


async def test_failed_launch_releases_guest_resources(
    tmp_path, unit_env, monkeypatch
) -> None:
    topo = BluetoothTopology(unit_env, "sim", tmp_path / "log")
    controller = topo.add_controller()
    socket_dir = topo.socket_dir
    run_on_test_loop(monkeypatch)

    guest = GuestRuntime(
        controller,
        state_dir=topo.socket_dir,
        log_dir=topo.test_log_dir,
        processes=topo.pm,
        kernel=tmp_path / "linux",
        init="/init",
        label="g",
        wall_clock_start=topo.env.wall_clock_start,
    )

    for _ in range(2):
        with pytest.raises(BSWorldSetupError, match="missing executable"):
            guest.boot(LINK)
        assert list(socket_dir.iterdir()) == []
        assert list(topo.test_log_dir.rglob("*.fifo")) == []


def uml_guest(topo, controller, label):
    return UmlGuest(topo, controller, kernel=Path("/linux"), init="/init", label=label)


async def test_topology_runs_one_guest_per_label_and_controller(
    tmp_path, unit_env
) -> None:
    topo = BluetoothTopology(unit_env, "sim", tmp_path / "log")
    controller, other_controller = topo.add_controller(), topo.add_controller()
    topo._simulation_loop = asyncio.get_running_loop()
    first = uml_guest(topo, controller, "first")
    topo._attach_uml_guest(first)

    with pytest.raises(ValueError, match="Controller is already attached"):
        topo._attach_uml_guest(uml_guest(topo, controller, "second"))
    with pytest.raises(ValueError, match="label is already in use"):
        topo._attach_uml_guest(uml_guest(topo, other_controller, "first"))

    topo._detach_uml_guest(first)
    topo._attach_uml_guest(uml_guest(topo, controller, "second"))


async def test_guest_starts_only_inside_run_on_its_topology(tmp_path, unit_env) -> None:
    topo = BluetoothTopology(unit_env, "sim", tmp_path / "log")
    other = BluetoothTopology(unit_env, "other", tmp_path / "other")
    controller = topo.add_controller()

    with pytest.raises(RuntimeError, match=r"inside topo.run\(main\)"):
        topo._attach_uml_guest(uml_guest(topo, controller, "early"))
    topo._simulation_loop = asyncio.get_running_loop()
    with pytest.raises(ValueError, match="does not belong to this topology"):
        topo._attach_uml_guest(uml_guest(topo, other.add_controller(), "foreign"))


async def test_guest_handle_tracks_the_guest_until_it_stops(
    tmp_path, unit_env, monkeypatch
) -> None:
    topo = BluetoothTopology(unit_env, "sim", tmp_path / "log")
    controller = topo.add_controller()
    topo._simulation_loop = asyncio.get_running_loop()
    calls = []

    # The Controller's loop is this loop.
    loop = asyncio.get_running_loop()
    worker = SimpleNamespace(
        post=loop.call_soon,
        call=lambda function, *args: asyncio.ensure_future(function(*args)),
    )
    monkeypatch.setattr(controller, "submit", partial(submit, worker))
    monkeypatch.setattr(controller, "host_port", lambda: asyncio.sleep(0, LINK))
    guest = uml_guest(topo, controller, "g")

    def fail_start(link):
        calls.append("boot")
        raise TimeoutError("boot timed out")

    monkeypatch.setattr(guest._runtime, "boot", fail_start)
    monkeypatch.setattr(guest._runtime, "close", lambda error: calls.append(error))
    with pytest.raises(TimeoutError, match="boot timed out") as failure:
        await guest.start()
    # A failed start still stops the guest, with the failure, and releases it.
    assert calls[0] == "boot"
    assert type(calls[1]) is TimeoutError and str(calls[1]) == str(failure.value)
    assert topo._uml_guests == []

    calls.clear()
    monkeypatch.setattr(guest._runtime, "boot", lambda link: calls.append("boot"))
    async with guest:
        assert topo._uml_guests == [guest]
    assert calls == ["boot", None]
    assert topo._uml_guests == []
