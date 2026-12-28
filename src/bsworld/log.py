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
"""Log lines on stdout and warnings on stderr, copied to the active test log.

Warnings are yellow when stderr is a terminal.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import IO


def _now() -> str:
    return f"[{datetime.now().strftime('%H:%M:%S.%f')[:-3]}]"


_lock = RLock()
_file_sink: IO[str] | None = None
_file_owner: object | None = None


def open_log_file(path: Path, *, owner: object | None = None) -> object:
    global _file_sink, _file_owner
    token = owner if owner is not None else object()
    with _lock:
        close_log_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        _file_sink = path.open("w", buffering=1)
        _file_owner = token
    return token


def close_log_file(*, owner: object | None = None) -> None:
    global _file_sink, _file_owner
    with _lock:
        if owner is not None and _file_owner is not owner:
            return
        fh = _file_sink
        _file_sink = None
        _file_owner = None
    if fh is not None:
        fh.close()


def _tee(line: str) -> None:
    with _lock:
        if _file_sink is not None:
            _file_sink.write(line)
            _file_sink.flush()


def _wrap(code: str, msg: str) -> str:
    return f"\033[{code}m{msg}\033[0m" if sys.stderr.isatty() else msg


def log(msg: str, *, tag: str = "bsworld") -> None:
    """Write one tagged line to stdout and the active log file."""
    line = f"{_now()} [{tag}] {msg}\n"
    print(line, end="", flush=True)
    _tee(line)


def warn(msg: str) -> None:
    line = f"{_now()} [bsworld][WARN] {msg}\n"
    print(_wrap("33", line), end="", file=sys.stderr, flush=True)
    _tee(line)
