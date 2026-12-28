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
"""ProcessManager: spawn each child into its own session group so cleanup can
take down the whole process tree, and kill in reverse spawn order on shutdown.
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from types import FrameType
from typing import IO

from ..errors import BSWorldSetupError
from ..log import log, warn

SignalHandler = signal.Handlers | Callable[[int, FrameType | None], None]

_HANDLED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
_signal_lock = RLock()
_signal_stack: list[tuple[ProcessManager, SignalHandler]] = []
_original_signal_handlers: dict[signal.Signals, SignalHandler] = {}


@dataclass
class Proc:
    name: str
    popen: subprocess.Popen
    log_path: Path

    @property
    def pid(self) -> int:
        return self.popen.pid

    def alive(self) -> bool:
        return self.popen.poll() is None


@dataclass
class ProcessManager:
    procs: list[Proc] = field(default_factory=list)
    _lock: RLock = field(default_factory=RLock, init=False, repr=False, compare=False)
    _signals_installed: bool = False
    _signal_handler: SignalHandler | None = field(default=None, init=False, repr=False)
    _previous_signal_handlers: dict[signal.Signals, SignalHandler] = field(
        default_factory=dict, init=False, repr=False
    )

    def spawn(
        self,
        name: str,
        cmd: list,
        *,
        cwd: Path,
        log_dir: Path,
        log_fh: IO,
        env: dict[str, str] | None = None,
    ) -> Proc:
        """Spawn a background process with stdout and stderr on ``log_fh``.

        The caller owns ``log_fh``. On an unexpected exit, cleanup reports the
        tail of ``<log_dir>/<name>.log``.
        """
        if not Path(cmd[0]).exists():
            raise BSWorldSetupError(f"missing executable: {cmd[0]}")
        if not cwd.exists() or not cwd.is_dir():
            raise BSWorldSetupError(f"spawn {name}: cwd not found: {cwd}")

        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{name}.log"

        argv = [str(c) for c in cmd]
        log(f"spawn {name}: {' '.join(argv)} (cwd={cwd})")
        log(f"    log -> {log_path}")

        # Start and register the child as one step: a cleanup in another
        # thread meanwhile waits for it, and then stops this child too.
        with self._lock:
            popen = subprocess.Popen(
                argv,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
                env=env,
            )
            proc = Proc(name=name, popen=popen, log_path=log_path)
            self.procs.append(proc)
        log(f"    pid={popen.pid}")
        return proc

    def stop(self, proc: Proc) -> None:
        """Stop one owned process while keeping other PHY participants alive."""
        # Claim the child before blocking on its exit. Signal cleanup may
        # run on the main thread while the guest's thread stops this child.
        with self._lock:
            try:
                self.procs.remove(proc)
            except ValueError:
                return
        self._report_exit(proc)
        if proc.alive():
            self._kill_session(proc.pid, signal.SIGKILL)
        self._wait(proc)

    def _report_exit(self, proc: Proc) -> None:
        rc = proc.popen.poll()
        if rc is not None and rc != 0:
            warn(f"{proc.name}: exited unexpectedly (rc={rc})")
            self._dump_tail(proc, lines=20)

    @staticmethod
    def _wait(proc: Proc) -> None:
        try:
            proc.popen.wait(timeout=5)
        except subprocess.TimeoutExpired:
            warn(f"{proc.name}: process did not exit after SIGKILL")

    def _dump_tail(self, proc: Proc, *, lines: int) -> None:
        try:
            with open(proc.log_path, "r", errors="replace") as fh:
                tail = fh.readlines()[-lines:]
        except FileNotFoundError:
            return
        if not tail:
            return
        log(f"--- last {len(tail)} log line(s) ---", tag=proc.name)
        for line in tail:
            log(line.rstrip("\n"), tag=proc.name)

    def cleanup(self) -> None:
        with self._lock:
            procs = self.procs
            self.procs = []
        if not procs:
            return
        for proc in procs:
            self._report_exit(proc)
        living = sum(1 for proc in procs if proc.alive())
        if living:
            log(f"stopping {living} background process(es)")
        for proc in reversed(procs):
            if proc.alive():
                log(f"    kill {proc.name} (pid={proc.pid})")
                self._kill_session(proc.pid, signal.SIGKILL)
        for proc in procs:
            self._wait(proc)

    @staticmethod
    def _kill_session(pid: int, sig: int) -> None:
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            return
        except PermissionError:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                return

    def install_signal_handlers(self) -> None:
        with _signal_lock:
            if self._signals_installed:
                return
            self._signals_installed = True

            def _handler(signum, _frame):
                log(f"caught signal {signum}; cleaning up")
                try:
                    self.cleanup()
                finally:
                    self.restore_signal_handlers()
                raise SystemExit(128 + signum)

            self._signal_handler = _handler
            if not _signal_stack:
                for sig in _HANDLED_SIGNALS:
                    _original_signal_handlers[sig] = signal.getsignal(sig)
            _signal_stack.append((self, _handler))
            for sig in _HANDLED_SIGNALS:
                self._previous_signal_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _handler)

    def restore_signal_handlers(self) -> None:
        with _signal_lock:
            if not self._signals_installed:
                return
            handler = self._signal_handler
            _signal_stack[:] = [
                entry for entry in _signal_stack if entry[0] is not self
            ]
            replacement: SignalHandler | None = (
                _signal_stack[-1][1] if _signal_stack else None
            )
            for sig in _HANDLED_SIGNALS:
                if signal.getsignal(sig) is handler:
                    target = (
                        replacement
                        if replacement is not None
                        else _original_signal_handlers.get(sig)
                    )
                    if target is not None:
                        signal.signal(sig, target)
            if not _signal_stack:
                _original_signal_handlers.clear()
            self._previous_signal_handlers.clear()
            self._signal_handler = None
            self._signals_installed = False


__all__ = ["Proc", "ProcessManager"]
