# Adapted for the independent BSController package.
# Copyright 2021-2022 Google LLC
# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


"""HCI packet codecs: constants, base codecs, commands, events, and data."""

from __future__ import annotations

from bscontroller.address import (
    Address as Address,
)
from bscontroller.address import (
    AddressType as AddressType,
)
from bscontroller.address import (
    OwnAddressType as OwnAddressType,
)
from bscontroller.errors import InvalidPacketError as InvalidPacketError
from bscontroller.linklayer.state import Role as Role

from . import codec as _codec
from . import commands as _commands
from . import constants as _constants
from . import data as _data
from . import events as _events

_PUBLIC_TYPES = (
    'Address',
    'AddressType',
    'CodecID',
    'CodingFormat',
    'CsRole',
    'CsRoleMask',
    'CsSnr',
    'CsSyncPhy',
    'CsSyncPhySupported',
    'CteType',
    'InvalidIsoDataError',
    'InvalidPacketError',
    'LmpFeature',
    'LmpFeatureMask',
    'OwnAddressType',
    'Phy',
    'PhyBit',
    'Role',
    'RttType',
    'SpecificationVersion',
    'hci_command_op_code',
)

_MODULES = (_constants, _codec, _data, _commands, _events)
_EXPORTED: list[str] = []
for _module in _MODULES:
    for _name, _value in vars(_module).items():
        if _name in _PUBLIC_TYPES or _name.startswith('HCI_'):
            globals()[_name] = _value
            _EXPORTED.append(_name)

__all__ = sorted(set(_EXPORTED))
