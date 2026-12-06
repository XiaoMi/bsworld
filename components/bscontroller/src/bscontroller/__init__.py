# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Standalone Bluetooth LE radio Controller and synchronized runtime."""

from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import hci as hci
    from .config import ControllerConfig as ControllerConfig
    from .runtime.capture import EllisysCapture as EllisysCapture
    from .runtime.host import HostConnection as HostConnection
    from .runtime.host import HostPort as HostPort
    from .runtime.session import RadioSession as RadioSession
    from .runtime.worker import DEFAULT_INBOX_POLL_US as DEFAULT_INBOX_POLL_US
    from .runtime.worker import RadioController as RadioController

# Importing a protocol module must not construct the HCI/runtime dependency tree.
# Keep the public convenience exports, loading their implementation when requested.
_EXPORTS = {
    'ControllerConfig': ('.config', 'ControllerConfig'),
    'DEFAULT_INBOX_POLL_US': ('.runtime.worker', 'DEFAULT_INBOX_POLL_US'),
    'EllisysCapture': ('.runtime.capture', 'EllisysCapture'),
    'hci': ('.hci', None),
    'HostConnection': ('.runtime.host', 'HostConnection'),
    'HostPort': ('.runtime.host', 'HostPort'),
    'RadioController': ('.runtime.worker', 'RadioController'),
    'RadioSession': ('.runtime.session', 'RadioSession'),
}


def __getattr__(name: str):
    if name not in _EXPORTS:
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
    module, attribute = _EXPORTS[name]
    imported = import_module(module, __name__)
    value = getattr(imported, attribute) if attribute else imported
    globals()[name] = value
    return value


try:
    __version__ = version('bscontroller')
except PackageNotFoundError:
    __version__ = '0+unknown'

__all__ = [
    'ControllerConfig',
    'DEFAULT_INBOX_POLL_US',
    'EllisysCapture',
    'hci',
    'HostConnection',
    'HostPort',
    'RadioController',
    'RadioSession',
]
