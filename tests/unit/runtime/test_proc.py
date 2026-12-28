# Copyright 2026 Xiaomi Corporation
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Unit tests for ProcessManager — process lifecycle, cleanup, signal handling."""

from __future__ import annotations

import signal
import subprocess
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock

import pytest

from bsworld.errors import BSWorldSetupError
from bsworld.runtime import proc as proc_mod
from bsworld.runtime.proc import Proc, ProcessManager


def spawn_logged(pm: ProcessManager, name: str, cmd: list, log_dir: Path) -> Proc:
    """Spawn with the output in ``<log_dir>/<name>.log``, as BSWorld's callers do."""
    log_dir.mkdir(parents=True, exist_ok=True)
    with open(log_dir / f"{name}.log", "wb") as log_fh:
        return pm.spawn(name, cmd, cwd=log_dir, log_dir=log_dir, log_fh=log_fh)


def test_spawn_reports_a_missing_executable(tmp_path) -> None:
    pm = ProcessManager()
    with pytest.raises(BSWorldSetupError, match="missing executable"):
        pm.spawn(
            "ghost",
            [tmp_path / "does-not-exist"],
            cwd=tmp_path,
            log_dir=tmp_path / "log",
            log_fh=Mock(),
        )


def test_spawn_reports_a_missing_working_directory(tmp_path) -> None:
    exe = tmp_path / "sh"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    pm = ProcessManager()
    with pytest.raises(BSWorldSetupError, match="cwd not found"):
        pm.spawn(
            "proc",
            [exe],
            cwd=tmp_path / "nope",
            log_dir=tmp_path / "log",
            log_fh=Mock(),
        )


def test_spawn_launches_process_and_writes_log(tmp_path) -> None:
    pm = ProcessManager()
    log_dir = tmp_path / "log"
    p = spawn_logged(pm, "echoer", ["/bin/sh", "-c", "echo out; echo err >&2"], log_dir)
    try:
        assert isinstance(p, Proc)
        assert p.pid > 0
        p.popen.wait(timeout=5)
        assert p.popen.poll() == 0
        assert not p.alive()
        assert (log_dir / "echoer.log").read_text() == "out\nerr\n"
    finally:
        pm.cleanup()


def test_cleanup_reaps_and_reports_running_processes(tmp_path, monkeypatch) -> None:
    logs: list[str] = []
    monkeypatch.setattr(proc_mod, "log", lambda msg, *, tag="bsworld": logs.append(msg))
    pm = ProcessManager()
    sleeper = None
    try:
        short = spawn_logged(pm, "short", ["/bin/true"], tmp_path)
        short.popen.wait(timeout=5)
        sleeper = spawn_logged(pm, "long", ["/bin/sleep", "30"], tmp_path)
        assert sleeper.alive()

        pm.cleanup()
        pm.cleanup()

        assert short.popen.returncode == 0
        assert sleeper.popen.returncode == -signal.SIGKILL
        assert pm.procs == []
        assert logs.count("stopping 1 background process(es)") == 1
        assert any("kill long" in message for message in logs)
        assert not any("kill short" in message for message in logs)
    finally:
        if sleeper is not None and sleeper.alive():
            sleeper.popen.kill()
            sleeper.popen.wait(timeout=5)
        pm.cleanup()


@pytest.mark.parametrize("has_log", [True, False], ids=["with-log", "missing-log"])
def test_cleanup_reports_unexpected_exit_and_available_log_tail(
    tmp_path, monkeypatch, has_log
) -> None:
    logs: list[tuple[str, str]] = []
    warns: list[str] = []
    monkeypatch.setattr(
        proc_mod, "log", lambda msg, *, tag="bsworld": logs.append((tag, msg))
    )
    monkeypatch.setattr(proc_mod, "warn", lambda msg: warns.append(msg))

    pm = ProcessManager()
    p = spawn_logged(
        pm, "crasher", ["/bin/sh", "-c", "echo boom >&2; exit 3"], tmp_path
    )
    try:
        p.popen.wait(timeout=5)
        if not has_log:
            p.log_path.unlink()
    finally:
        pm.cleanup()

    assert warns == ["crasher: exited unexpectedly (rc=3)"]
    assert (("crasher", "boom") in logs) is has_log


def test_kill_session_falls_back_to_os_kill_on_permission_error(monkeypatch) -> None:
    events: list[tuple[str, int, int]] = []

    def fake_killpg(pid, sig):
        events.append(("killpg", pid, sig))
        raise PermissionError

    def fake_kill(pid, sig):
        events.append(("kill", pid, sig))

    monkeypatch.setattr(proc_mod.os, "killpg", fake_killpg)
    monkeypatch.setattr(proc_mod.os, "kill", fake_kill)

    ProcessManager._kill_session(123, signal.SIGTERM)

    assert events == [("killpg", 123, signal.SIGTERM), ("kill", 123, signal.SIGTERM)]


def test_kill_session_ignores_missing_process(monkeypatch) -> None:
    def fake_killpg(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(proc_mod.os, "killpg", fake_killpg)
    # Should not raise.
    ProcessManager._kill_session(999, signal.SIGKILL)


def test_install_signal_handlers_is_idempotent(monkeypatch) -> None:
    previous = {sig: object() for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    current = dict(previous)
    installed: list[int] = []

    def fake_signal(sig, handler):  # noqa: ANN001
        installed.append(sig)
        current[sig] = handler

    monkeypatch.setattr(proc_mod.signal, "getsignal", current.__getitem__)
    monkeypatch.setattr(proc_mod.signal, "signal", fake_signal)
    pm = ProcessManager()

    pm.install_signal_handlers()
    first = list(installed)
    pm.install_signal_handlers()

    assert pm._signals_installed is True
    assert installed == first  # second call is a no-op
    assert set(first) == {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}

    pm.restore_signal_handlers()

    assert pm._signals_installed is False
    assert current == previous


def test_interleaved_signal_handlers_restore_original_and_preserve_external(
    monkeypatch,
) -> None:
    previous = {sig: object() for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    current = dict(previous)

    def fake_signal(sig, handler):  # noqa: ANN001
        current[sig] = handler

    monkeypatch.setattr(proc_mod.signal, "getsignal", current.__getitem__)
    monkeypatch.setattr(proc_mod.signal, "signal", fake_signal)
    first, second = ProcessManager(), ProcessManager()

    first.install_signal_handlers()
    second.install_signal_handlers()
    first.restore_signal_handlers()
    second.restore_signal_handlers()
    assert current == previous

    # An external handler registered after install must not be overwritten.
    external = object()
    first.install_signal_handlers()
    current[signal.SIGINT] = external
    first.restore_signal_handlers()
    assert current[signal.SIGINT] is external
    assert current[signal.SIGTERM] is previous[signal.SIGTERM]
    assert current[signal.SIGHUP] is previous[signal.SIGHUP]


@pytest.mark.parametrize("restore_order", ["ab", "ba"])
def test_signal_restore_preserves_external_handler_installed_between_managers(
    monkeypatch, restore_order: str
) -> None:
    previous = {sig: object() for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    current = dict(previous)

    def fake_signal(sig, handler):  # noqa: ANN001
        current[sig] = handler

    monkeypatch.setattr(proc_mod.signal, "getsignal", current.__getitem__)
    monkeypatch.setattr(proc_mod.signal, "signal", fake_signal)

    external = object()
    first, second = ProcessManager(), ProcessManager()
    first.install_signal_handlers()
    current[signal.SIGINT] = external
    second.install_signal_handlers()

    if restore_order == "ab":
        first.restore_signal_handlers()
        second.restore_signal_handlers()
    else:
        second.restore_signal_handlers()
        first.restore_signal_handlers()

    assert current[signal.SIGINT] is external
    assert current[signal.SIGTERM] is previous[signal.SIGTERM]
    assert current[signal.SIGHUP] is previous[signal.SIGHUP]


def test_stop_releases_only_the_selected_process(tmp_path):
    pm = ProcessManager()
    try:
        first = spawn_logged(pm, "first", ["/bin/sleep", "30"], tmp_path)
        second = spawn_logged(pm, "second", ["/bin/sleep", "30"], tmp_path)
        pm.stop(first)
        pm.stop(first)
        assert not first.alive()
        assert second.alive()
        assert pm.procs == [second]
    finally:
        pm.cleanup()


@pytest.mark.parametrize("method", ["stop", "cleanup"])
def test_process_reaping_reports_errors_and_releases_bookkeeping(
    tmp_path, monkeypatch, method
):
    warnings = []
    monkeypatch.setattr(proc_mod, "warn", warnings.append)
    popen = Mock()
    popen.poll.return_value = 0
    popen.wait.side_effect = subprocess.TimeoutExpired("child", 5)
    proc = Proc("child", popen, tmp_path / "child.log")
    pm = ProcessManager(procs=[proc])

    if method == "stop":
        pm.stop(proc)
    else:
        pm.cleanup()

    assert warnings == ["child: process did not exit after SIGKILL"]
    assert pm.procs == []


def test_stop_and_signal_cleanup_reap_each_child_once(tmp_path, monkeypatch):
    first = Proc("first", Mock(), tmp_path / "first.log")
    second = Proc("second", Mock(), tmp_path / "second.log")
    for child in (first, second):
        child.popen.poll.return_value = 0
    pm = ProcessManager(procs=[first, second])

    def report_exit(child):
        if child is first:
            pm.cleanup()

    monkeypatch.setattr(pm, "_report_exit", report_exit)
    pm.stop(first)

    for child in (first, second):
        child.popen.wait.assert_called_once_with(timeout=5)
    assert pm.procs == []


def test_cleanup_waits_for_a_spawn_in_progress(tmp_path, monkeypatch):
    """A child that another thread is starting still belongs to cleanup.

    Steps:
        1. Start a real child in a worker thread, and hold it between its
           creation and its registration.
        2. Run cleanup in another thread meanwhile, then let the spawn go on.

    Expected:
        - Cleanup waits for the spawn and stops the new child: no child is
          left running, and none stays registered.
    """
    created, release = Event(), Event()
    popen = subprocess.Popen

    def start_and_hold(*args, **kwargs):
        child = popen(*args, **kwargs)
        created.set()
        assert release.wait(5)
        return child

    monkeypatch.setattr(proc_mod.subprocess, "Popen", start_and_hold)
    pm = ProcessManager()
    spawned = []
    spawn = Thread(
        target=lambda: spawned.append(
            spawn_logged(pm, "child", ["/bin/sleep", "15"], tmp_path)
        )
    )
    spawn.start()
    assert created.wait(5)
    cleanup = Thread(target=pm.cleanup)
    cleanup.start()
    cleanup.join(0.2)
    # Cleanup waits for the spawn in progress, rather than miss its child.
    assert cleanup.is_alive()
    release.set()
    spawn.join(5)
    cleanup.join(5)
    (child,) = spawned
    assert not child.alive()
    assert pm.procs == []
