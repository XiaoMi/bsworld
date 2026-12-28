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


"""Generic HCI packet, command, return parameter, and event codec bases."""

from __future__ import annotations

import collections
import dataclasses
import logging
import struct
from collections.abc import Callable
from dataclasses import field
from typing import Any, ClassVar, Generic, Self, SupportsBytes, TypeVar, cast

from bscontroller.colors import color
from bscontroller.errors import ErrorCode as HCI_ErrorCode
from bscontroller.errors import InvalidArgumentError, InvalidPacketError
from bscontroller.serialization import (
    FieldMetadata,
    Fields,
    FieldSpec,
    metadata,
    name_or_number,
)

from . import constants as _constants
from .constants import (
    HCI_COMMAND_PACKET,
    HCI_EVENT_PACKET,
    HCI_LE_META_EVENT,
    HCI_VENDOR_EVENT,
    key_with_value,
)

logger = logging.getLogger(__name__)


class InvalidIsoDataError(InvalidPacketError):
    """The H4 frame is complete but its ISO data load has an invalid layout."""


# -----------------------------------------------------------------------------
# Generic HCI object
# -----------------------------------------------------------------------------
class HCI_Object:
    fields: Fields

    @staticmethod
    def init_from_fields(hci_object, fields, values):
        if isinstance(values, dict):
            for field in fields:
                if isinstance(field, list):
                    # The field is an array, up-level the array field names
                    for sub_field_name, _ in field:
                        setattr(hci_object, sub_field_name, values[sub_field_name])
                else:
                    field_name = field[0]
                    setattr(hci_object, field_name, values[field_name])
        else:
            for field_name, field_value in zip(fields, values):
                setattr(hci_object, field_name, field_value)

    @staticmethod
    def parse_field(data: bytes, offset: int, field_type: FieldSpec):
        # The field_type may be a dictionary with a mapper, parser, and/or size
        if isinstance(field_type, dict):
            if 'size' in field_type:
                field_type = field_type['size']
            elif 'parser' in field_type:
                field_type = field_type['parser']

        # Parse the field
        match field_type:
            case '*':
                # The rest of the bytes
                field_value = data[offset:]
                return (field_value, len(field_value))
            case 'v':
                # Variable-length bytes field, with 1-byte length at the beginning
                field_length = data[offset]
                offset += 1
                field_value = data[offset : offset + field_length]
                return (field_value, field_length + 1)
            case 1:
                # 8-bit unsigned
                return (data[offset], 1)
            case -1:
                # 8-bit signed
                return (struct.unpack_from('b', data, offset)[0], 1)
            case 2:
                # 16-bit unsigned
                return (struct.unpack_from('<H', data, offset)[0], 2)
            case '>2':
                # 16-bit unsigned big-endian
                return (struct.unpack_from('>H', data, offset)[0], 2)
            case -2:
                # 16-bit signed
                return (struct.unpack_from('<h', data, offset)[0], 2)
            case 3:
                # 24-bit unsigned
                padded = data[offset : offset + 3] + bytes([0])
                return (struct.unpack('<I', padded)[0], 3)
            case 4:
                # 32-bit unsigned
                return (struct.unpack_from('<I', data, offset)[0], 4)
            case '>4':
                # 32-bit unsigned big-endian
                return (struct.unpack_from('>I', data, offset)[0], 4)
            case int() if 4 < field_type <= 256:
                # Byte array (from 5 up to 256 bytes)
                return (data[offset : offset + field_type], field_type)

        if callable(field_type):
            new_offset, field_value = field_type(data, offset)
            return (field_value, new_offset - offset)

        raise InvalidArgumentError(f'unknown field type {field_type}')

    @classmethod
    def dict_and_offset_from_bytes(
        cls, data: bytes, offset: int, object_fields: Fields
    ) -> tuple[int, collections.OrderedDict[str, Any]]:
        result = collections.OrderedDict[str, Any]()
        for object_field in object_fields:
            if isinstance(object_field, list):
                # This is an array field, starting with a 1-byte item count.
                item_count = data[offset]
                offset += 1
                # Set fields first, because item_count might be 0.
                for sub_field_name, _ in object_field:
                    result[sub_field_name] = []

                for _ in range(item_count):
                    for sub_field_name, sub_field_type in object_field:
                        value, size = HCI_Object.parse_field(
                            data, offset, sub_field_type
                        )
                        result[sub_field_name].append(value)
                        offset += size
                continue

            field_name, field_type = object_field
            assert isinstance(field_name, str)
            field_value, field_size = HCI_Object.parse_field(
                data, offset, cast(FieldSpec, field_type)
            )
            result[field_name] = field_value
            offset += field_size

        return (offset, result)

    @staticmethod
    def dict_from_bytes(data, offset, fields):
        return HCI_Object.dict_and_offset_from_bytes(data, offset, fields)[1]

    @staticmethod
    def serialize_field(field_value: Any, field_type: FieldSpec) -> bytes:
        # The field_type may be a dictionary with a mapper, parser, serializer,
        # and/or size
        serializer = None
        if isinstance(field_type, dict):
            if 'serializer' in field_type:
                serializer = field_type['serializer']
            if 'size' in field_type:
                field_type = field_type['size']

        # Serialize the field
        if serializer:
            return serializer(field_value)
        match field_type:
            case 1:
                # 8-bit unsigned
                return bytes([field_value])
            case -1:
                # 8-bit signed
                return struct.pack('b', field_value)
            case 2:
                # 16-bit unsigned
                return struct.pack('<H', field_value)
            case '>2':
                # 16-bit unsigned big-endian
                return struct.pack('>H', field_value)
            case -2:
                # 16-bit signed
                return struct.pack('<h', field_value)
            case 3:
                # 24-bit unsigned
                return struct.pack('<I', field_value)[0:3]
            case 4:
                # 32-bit unsigned
                return struct.pack('<I', field_value)
            case '>4':
                # 32-bit unsigned big-endian
                return struct.pack('>I', field_value)
            case '*':
                if isinstance(field_value, int):
                    if 0 <= field_value <= 255:
                        return bytes([field_value])
                    else:
                        raise InvalidArgumentError('value too large for *-typed field')
                else:
                    return bytes(field_value)
            case 'v':
                # Variable-length bytes field, with 1-byte length at the beginning
                field_bytes = bytes(field_value)
                field_length = len(field_bytes)
                return bytes([field_length]) + field_bytes
        if isinstance(field_value, (bytes, bytearray, SupportsBytes)):
            field_bytes = bytes(field_value)
            if isinstance(field_type, int) and 4 < field_type <= 256:
                # Truncate or pad with zeros if the field is too long or too short
                if len(field_bytes) < field_type:
                    return field_bytes + bytes(field_type - len(field_bytes))
                elif len(field_bytes) > field_type:
                    return field_bytes[:field_type]
            return field_bytes

        raise InvalidArgumentError(
            f"don't know how to serialize type {type(field_value)}"
        )

    @staticmethod
    def dict_to_bytes(hci_object, object_fields):
        result = bytearray()
        for object_field in object_fields:
            if isinstance(object_field, list):
                # The field is an array. The serialized form starts with a 1-byte
                # item count. We use the length of the first array field as the
                # array count, since all array fields have the same number of items.
                item_count = len(hci_object[object_field[0][0]])
                result += bytes([item_count]) + b''.join(
                    b''.join(
                        HCI_Object.serialize_field(
                            hci_object[sub_field_name][i], sub_field_type
                        )
                        for sub_field_name, sub_field_type in object_field
                    )
                    for i in range(item_count)
                )
                continue

            field_name, field_type = object_field
            result += HCI_Object.serialize_field(hci_object[field_name], field_type)

        return bytes(result)

    @classmethod
    def from_bytes(cls, data, offset, fields):
        return cls(fields, **cls.dict_from_bytes(data, offset, fields))

    def __bytes__(self):
        return HCI_Object.dict_to_bytes(self.__dict__, self.fields)

    @staticmethod
    def parse_length_prefixed_bytes(data, offset, *, padded_size=0):
        length = data[offset]
        if padded_size and length + 1 > padded_size:
            raise InvalidPacketError('data exceeds its padded field')
        return offset + (padded_size or length + 1), data[
            offset + 1 : offset + 1 + length
        ]

    @staticmethod
    def serialize_length_prefixed_bytes(data, padded_size=0):
        prefixed_size = 1 + len(data)
        padding = (
            bytes(padded_size - prefixed_size) if prefixed_size < padded_size else b''
        )
        return bytes([len(data)]) + data + padding

    @staticmethod
    def format_field_value(value, indentation):
        if isinstance(value, bytes):
            return value.hex()

        if isinstance(value, HCI_Object):
            return '\n' + value.to_string(indentation)

        return str(value)

    @staticmethod
    def stringify_field(
        field_name, field_type, field_value, indentation, value_mappers
    ):
        value_mapper = None
        if isinstance(field_type, dict):
            # Get the value mapper from the specifier
            value_mapper = field_type.get('mapper')

        # Check if there's a matching mapper passed
        if value_mappers:
            value_mapper = value_mappers.get(field_name, value_mapper)

        # Map the value if we have a mapper
        if value_mapper is not None:
            field_value = value_mapper(field_value)

        # Get the string representation of the value
        return HCI_Object.format_field_value(
            field_value, indentation=indentation + '  '
        )

    @staticmethod
    def format_fields(hci_object, object_fields, indentation='', value_mappers=None):
        if not object_fields:
            return ''

        # Build array of formatted key:value pairs
        field_strings = []
        for object_field in object_fields:
            if isinstance(object_field, list):
                for sub_field in object_field:
                    sub_field_name, sub_field_type = sub_field
                    item_count = len(hci_object[sub_field_name])
                    for i in range(item_count):
                        field_strings.append(
                            (
                                f'{sub_field_name}[{i}]',
                                HCI_Object.stringify_field(
                                    sub_field_name,
                                    sub_field_type,
                                    hci_object[sub_field_name][i],
                                    indentation,
                                    value_mappers,
                                ),
                            ),
                        )
                continue

            field_name, field_type = object_field
            field_value = hci_object[field_name]
            field_strings.append(
                (
                    field_name,
                    HCI_Object.stringify_field(
                        field_name, field_type, field_value, indentation, value_mappers
                    ),
                ),
            )

        # Measure the widest field name
        max_field_name_length = max((len(s[0]) for s in field_strings), default=0)
        sep = ':'
        return '\n'.join(
            f'{indentation}'
            f'{color(f"{field_name + sep:{1 + max_field_name_length}}", "cyan")}'
            f' {field_value}'
            for field_name, field_value in field_strings
        )

    @classmethod
    def fields_from_dataclass(cls, obj: Any) -> list[Any]:
        stack: list[list[Any]] = [[]]
        for object_field in dataclasses.fields(obj):
            # Fields without metadata should be ignored.
            if not isinstance(
                (metadata := object_field.metadata.get("bscontroller.wire")),
                FieldMetadata,
            ):
                continue
            if metadata.list_begin:
                stack.append([])
            if metadata.spec:
                stack[-1].append((object_field.name, metadata.spec))
            if metadata.list_end:
                top = stack.pop()
                stack[-1].append(top)
        return stack[0]

    def __init__(self, fields, **kwargs):
        self.fields = fields
        self.init_from_fields(self, fields, kwargs)

    def to_string(self, indentation='', value_mappers=None):
        return HCI_Object.format_fields(
            self.__dict__, self.fields, indentation, value_mappers
        )

    def __str__(self):
        return self.to_string()


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Dataclass_Object(HCI_Object):
    def __post_init__(self) -> None:
        self.fields = HCI_Object.fields_from_dataclass(self)

    @classmethod
    def parse_from_bytes(cls, data: bytes, offset: int) -> tuple[int, Self]:
        fields = HCI_Object.fields_from_dataclass(cls)
        offset, kwargs = HCI_Object.dict_and_offset_from_bytes(data, offset, fields)
        return offset, cls(**kwargs)


# -----------------------------------------------------------------------------
class HCI_Packet:
    """Abstract Base class for HCI packets."""

    hci_packet_type: int
    packet_classes: ClassVar[dict[int, type[HCI_Packet]]] = {}

    @classmethod
    def from_bytes(cls, packet: bytes) -> HCI_Packet:
        try:
            packet_type = packet[0]
            packet_class = cls.packet_classes.get(packet_type)
            if packet_class is not None:
                return packet_class.from_bytes(packet)
            return HCI_CustomPacket(packet)
        except InvalidIsoDataError:
            # The receiving Controller logs and discards this complete H4 frame.
            raise
        except Exception as e:
            logger.error(f'error parsing HCI packet [{packet.hex()}]: {e}')
            raise

    def __init__(self, name: str) -> None:
        self.name = name

    def __bytes__(self) -> bytes:
        raise NotImplementedError

    def __repr__(self) -> str:
        return self.name


# -----------------------------------------------------------------------------
class HCI_CustomPacket(HCI_Packet):
    def __init__(self, payload: bytes) -> None:
        super().__init__('HCI_CUSTOM_PACKET')
        self.hci_packet_type = payload[0]
        self.payload = payload

    def __bytes__(self) -> bytes:
        return self.payload


# -----------------------------------------------------------------------------
class HCI_Command(HCI_Packet):
    '''
    See Bluetooth spec @ Vol 2, Part E - 5.4.1 HCI Command Packet
    '''

    hci_packet_type = HCI_COMMAND_PACKET
    command_names: dict[int, str] = {}
    command_classes: dict[int, type[HCI_Command]] = {}
    op_code: int
    fields: Fields = ()
    # Some variable-length commands retain partial fields for diagnostic decoding.
    complete: bool = True
    _parameters: bytes = b''

    _Command = TypeVar("_Command", bound="HCI_Command")

    @classmethod
    def command(cls, subclass: type[_Command]) -> type[_Command]:
        '''
        Decorator used to declare and register subclasses
        '''

        # Subclasses may set parameters as ClassVar, or inferred from class name.
        if not hasattr(subclass, 'name'):
            subclass.name = subclass.__name__.upper()
        if not hasattr(subclass, 'op_code'):
            op_code = key_with_value(subclass.command_names, subclass.name)
            if op_code is None:
                raise KeyError(f'command {subclass.name} not found in command_names')
            subclass.op_code = op_code

        if dataclasses.is_dataclass(subclass):
            subclass.fields = HCI_Object.fields_from_dataclass(subclass)

        # Register a factory for this class
        cls.command_classes[subclass.op_code] = subclass

        return subclass

    @staticmethod
    def command_map(symbols: dict[str, Any]) -> dict[int, str]:
        return {
            command_code: command_name
            for (command_name, command_code) in symbols.items()
            if command_name.startswith('HCI_') and command_name.endswith('_COMMAND')
        }

    @classmethod
    def register_commands(cls, symbols: dict[str, Any]) -> None:
        cls.command_names.update(cls.command_map(symbols))

    @staticmethod
    def split_packet(packet: bytes) -> tuple[int, bytes]:
        """Read the opcode and parameters of a complete H4 command."""
        if len(packet) < 4:
            raise InvalidPacketError('incomplete HCI command header')
        op_code, length = struct.unpack_from('<HB', packet, 1)
        parameters = packet[4:]
        if len(parameters) != length:
            raise InvalidPacketError('invalid packet length')
        return op_code, parameters

    @staticmethod
    def from_bytes(packet: bytes) -> HCI_Command:
        op_code, parameters = HCI_Command.split_packet(packet)
        # Look for a registered class
        cls = HCI_Command.command_classes.get(op_code)
        if cls is None:
            # No class registered, just use a generic instance
            return HCI_Command(parameters, op_code=op_code)

        return cls.from_parameters(parameters)

    @classmethod
    def from_parameters(cls, parameters: bytes) -> HCI_Command:
        end, values = HCI_Object.dict_and_offset_from_bytes(parameters, 0, cls.fields)
        if end != len(parameters):
            raise InvalidPacketError('invalid HCI command parameter length')
        command = cls(**values)
        command.parameters = parameters
        return command

    @classmethod
    def decode_parameters(cls, parameters: bytes) -> HCI_Command:
        """Decode a complete command for dispatch. A partial command cannot execute."""
        try:
            command = cls.from_parameters(parameters)
        except (ValueError, IndexError, struct.error) as error:
            raise InvalidPacketError('invalid HCI command parameters') from error
        if not command.complete:
            raise InvalidPacketError('incomplete HCI command parameters')
        return command

    @classmethod
    def command_name(cls, op_code: int) -> str:
        if name := cls.command_names.get(op_code):
            return name
        if (subclass := cls.command_classes.get(op_code)) and subclass.name:
            return subclass.name
        return f'[OGF=0x{op_code >> 10:02x}, OCF=0x{op_code & 0x3FF:04x}]'

    def __init__(
        self,
        parameters: bytes | None = None,
        *,
        op_code: int | None = None,
        **kwargs,
    ) -> None:
        # op_code should be set in cls.
        if op_code is not None:
            self.op_code = op_code
        super().__init__(HCI_Command.command_name(self.op_code))
        if self.fields and kwargs:
            HCI_Object.init_from_fields(self, self.fields, kwargs)
            if parameters is None:
                parameters = HCI_Object.dict_to_bytes(kwargs, self.fields)
        self.parameters = parameters or b''

    @property
    def parameters(self) -> bytes:
        if not self._parameters:
            self._parameters = HCI_Object.dict_to_bytes(self.__dict__, self.fields)
        return self._parameters

    @parameters.setter
    def parameters(self, parameters: bytes):
        self._parameters = parameters

    def __bytes__(self) -> bytes:
        parameters = b'' if self.parameters is None else self.parameters
        return (
            struct.pack('<BHB', HCI_COMMAND_PACKET, self.op_code, len(parameters))
            + parameters
        )

    def __str__(self):
        result = color(self.name, 'green')
        if self.fields:
            result += ':\n' + HCI_Object.format_fields(self.__dict__, self.fields, '  ')
        else:
            if self.parameters:
                result += f': {self.parameters.hex()}'
        return result


HCI_Command.register_commands(vars(_constants))
HCI_Packet.packet_classes[HCI_COMMAND_PACKET] = HCI_Command


# -----------------------------------------------------------------------------
class HCI_AsyncCommand(HCI_Command):
    '''
    HCI Commands for which the expected response is an HCI_Command_Status_Event.
    '''


# -----------------------------------------------------------------------------
class HCI_ReturnParameters(HCI_Object):
    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        return cls(**HCI_Object.dict_from_bytes(parameters, 0, cls.fields))


@dataclasses.dataclass
class HCI_GenericReturnParameters(HCI_ReturnParameters):
    fields = [('data', '*')]
    data: bytes = field(metadata=metadata('*'))


@dataclasses.dataclass
class HCI_StatusReturnParameters(HCI_ReturnParameters):
    status: HCI_ErrorCode = field(metadata=HCI_ErrorCode.type_metadata(1))

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self | HCI_StatusReturnParameters:
        status = HCI_ErrorCode(parameters[0])

        if status != HCI_ErrorCode.SUCCESS:
            # Don't parse further, just return the status.
            return HCI_StatusReturnParameters(status=status)

        return cls(**HCI_Object.dict_from_bytes(parameters, 0, cls.fields))


@dataclasses.dataclass
class HCI_GenericStatusReturnParameters(HCI_StatusReturnParameters):
    fields = [('status', 1), ('data', '*')]
    data: bytes = field(metadata=metadata('*'))


@dataclasses.dataclass
class HCI_StatusAndConnectionHandleReturnParameters(HCI_StatusReturnParameters):
    connection_handle: int = field(metadata=metadata(2))


_RP = TypeVar('_RP', bound=HCI_ReturnParameters)


class HCI_SyncCommand(HCI_Command, Generic[_RP]):
    '''
    HCI Commands for which the expected response is an HCI_Command_Complete_Event.
    '''

    return_parameters_class: type[_RP]

    _SyncCommand = TypeVar("_SyncCommand", bound="HCI_SyncCommand")

    @classmethod
    def sync_command(
        cls: type[_SyncCommand], return_parameters_class: type[_RP]
    ) -> Callable[[type[_SyncCommand]], type[_SyncCommand]]:
        '''
        Decorator used to declare and register subclasses and setup their
        `return_parameters_class` attribute.
        '''

        _SyncCommand = TypeVar("_SyncCommand", bound="HCI_SyncCommand")

        def inner(cls: type[_SyncCommand]) -> type[_SyncCommand]:
            cls = HCI_Command.command(cls)
            cls.return_parameters_class = return_parameters_class
            return_parameters_class.fields = HCI_Object.fields_from_dataclass(
                cls.return_parameters_class
            )
            return cls

        return inner

    @classmethod
    def parse_return_parameters(cls, parameters: bytes) -> _RP:
        return cls.return_parameters_class.from_parameters(parameters)

    @classmethod
    def error_return_parameters(
        cls, status: HCI_ErrorCode, parameters: bytes
    ) -> HCI_StatusReturnParameters:
        """Echo the supplied identifier following Status (Vol 4, Part E, 4.5.1)."""
        returned = cls.return_parameters_class.fields
        if (
            cls.fields
            and len(returned) > 1
            and isinstance(cls.fields[0], tuple)
            and cls.fields[0] == returned[1]
        ):
            name, size = cls.fields[0]
            if name == 'bd_addr':
                size = 6
            if (
                (name.endswith('handle') or name in ('bd_addr', 'cig_id'))
                and isinstance(size, int)
                and len(parameters) >= size
            ):
                return HCI_GenericStatusReturnParameters(status, parameters[:size])
        return HCI_StatusReturnParameters(status)


# -----------------------------------------------------------------------------
# HCI Events
# -----------------------------------------------------------------------------
class HCI_Event(HCI_Packet):
    '''
    See Bluetooth spec @ Vol 2, Part E - 5.4.4 HCI Event Packet
    '''

    hci_packet_type = HCI_EVENT_PACKET
    event_names: dict[int, str] = {}
    event_classes: dict[int, type[HCI_Event]] = {}
    event_code: int
    fields: Fields = ()
    _parameters: bytes = b''

    _Event = TypeVar("_Event", bound="HCI_Event")

    @classmethod
    def event(cls, subclass: type[_Event]) -> type[_Event]:
        '''
        Decorator used to declare and register subclasses
        '''
        # Subclasses may set parameters as ClassVar, or inferred from class name.
        if not hasattr(subclass, 'name'):
            subclass.name = subclass.__name__.upper()
        if not hasattr(subclass, 'event_code'):
            event_code = key_with_value(subclass.event_names, subclass.name)
            if event_code is None:
                raise KeyError(f'event {subclass.name} not found in event_names')
            subclass.event_code = event_code

        if dataclasses.is_dataclass(subclass):
            subclass.fields = HCI_Object.fields_from_dataclass(subclass)

        # Register a factory for this class
        cls.event_classes[subclass.event_code] = subclass
        return subclass

    @staticmethod
    def event_map(symbols: dict[str, Any]) -> dict[int, str]:
        return {
            event_code: event_name
            for (event_name, event_code) in symbols.items()
            if event_name.startswith('HCI_')
            and not event_name.startswith('HCI_LE_')
            and event_name.endswith('_EVENT')
        }

    @classmethod
    def event_name(cls, event_code: int) -> str:
        if (subclass := cls.event_classes.get(event_code)) and subclass.name:
            return subclass.name
        return name_or_number(cls.event_names, event_code)

    @staticmethod
    def register_events(symbols: dict[str, Any]) -> None:
        HCI_Event.event_names.update(HCI_Event.event_map(symbols))

    @classmethod
    def from_bytes(cls, packet: bytes) -> HCI_Event:
        event_code = packet[1]
        parameters_length = packet[2]
        if len(packet) < 3 + parameters_length:
            raise InvalidPacketError(
                f'invalid parameters length (packet={packet.hex()}): '
                f'expected {parameters_length}, got {len(packet) - 3})'
            )
        if len(packet) > 3 + parameters_length:
            logger.warning(
                f'truncating parameters (packet={packet.hex()}): '
                f'from {len(packet) - 3} to {parameters_length}'
            )

        parameters = packet[3 : 3 + parameters_length]

        subclass: type[HCI_Event] | None
        if event_code == HCI_LE_META_EVENT:
            # We do this dispatch here and not in the subclass in order to avoid call
            # loops
            subevent_code = parameters[0]
            subclass = HCI_LE_Meta_Event.subevent_classes.get(subevent_code)
            if subclass is None:
                # No class registered, just use a generic class instance
                return HCI_LE_Meta_Event(
                    subevent_code=subevent_code, parameters=parameters
                )
        elif event_code == HCI_VENDOR_EVENT:
            return HCI_Vendor_Event(data=parameters)
        else:
            subclass = HCI_Event.event_classes.get(event_code)
            if subclass is None:
                # No class registered, just use a generic class instance
                return HCI_Event(event_code=event_code, parameters=parameters)

        # Invoke the factory to create a new instance
        return subclass.from_parameters(parameters)

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        event = cls(**HCI_Object.dict_from_bytes(parameters, 0, cls.fields))
        event.parameters = parameters
        return event

    def __init__(
        self,
        parameters: bytes | None = None,
        *,
        event_code: int | None = None,
        **kwargs,
    ):
        if event_code is not None:
            self.event_code = event_code
        super().__init__(HCI_Event.event_name(self.event_code))
        if self.fields and kwargs:
            HCI_Object.init_from_fields(self, self.fields, kwargs)
            if parameters is None:
                parameters = HCI_Object.dict_to_bytes(kwargs, self.fields)
        self.parameters = parameters or b''

    @property
    def parameters(self) -> bytes:
        if not self._parameters:
            self._parameters = HCI_Object.dict_to_bytes(self.__dict__, self.fields)
        return self._parameters

    @parameters.setter
    def parameters(self, parameters: bytes):
        self._parameters = parameters

    def __bytes__(self) -> bytes:
        parameters = self.parameters
        return bytes([HCI_EVENT_PACKET, self.event_code, len(parameters)]) + parameters

    def __str__(self):
        result = color(self.name, 'magenta')
        if self.fields:
            result += ':\n' + HCI_Object.format_fields(self.__dict__, self.fields, '  ')
        else:
            if self.parameters:
                result += f': {self.parameters.hex()}'
        return result


HCI_Event.register_events(vars(_constants))
HCI_Packet.packet_classes[HCI_EVENT_PACKET] = HCI_Event


# -----------------------------------------------------------------------------
class HCI_Extended_Event(HCI_Event):
    '''
    HCI_Event subclass for events that have a subevent code.
    '''

    subevent_names: dict[int, str] = {}
    subevent_classes: dict[int, type[HCI_Extended_Event]] = {}
    subevent_code: int
    _parameters: bytes = b''

    _ExtendedEvent = TypeVar("_ExtendedEvent", bound="HCI_Extended_Event")

    # TODO: Remove type ignore after migrating HCI_Event.
    @classmethod
    def event(cls, subclass: type[_ExtendedEvent]) -> type[_ExtendedEvent]:  # type: ignore[override]
        '''
        Decorator used to declare and register subclasses
        '''
        # Subclasses may set parameters as ClassVar, or inferred from class name.
        if not hasattr(subclass, 'name'):
            subclass.name = subclass.__name__.upper()
        if not hasattr(subclass, 'subevent_code'):
            subevent_code = key_with_value(subclass.subevent_names, subclass.name)
            if subevent_code is None:
                raise KeyError(f'subevent {subclass.name} not found in subevent_names')
            subclass.subevent_code = subevent_code

        if dataclasses.is_dataclass(subclass):
            subclass.fields = HCI_Object.fields_from_dataclass(subclass)

        # Register a factory for this class
        cls.subevent_classes[subclass.subevent_code] = subclass

        return subclass

    @property
    def parameters(self) -> bytes:
        if not self._parameters:
            self._parameters = bytes([self.subevent_code]) + HCI_Object.dict_to_bytes(
                self.__dict__, self.fields
            )
        return self._parameters

    @parameters.setter
    def parameters(self, parameters: bytes):
        self._parameters = parameters

    @classmethod
    def subevent_name(cls, subevent_code: int) -> str:
        if subevent_name := cls.subevent_names.get(subevent_code):
            return subevent_name
        if (subclass := cls.subevent_classes.get(subevent_code)) and subclass.name:
            return subclass.name

        return f'{cls.__name__.upper()}[0x{subevent_code:02X}]'

    @staticmethod
    def subevent_map(symbols: dict[str, Any]) -> dict[int, str]:
        return {
            subevent_code: subevent_name
            for (subevent_name, subevent_code) in symbols.items()
            if subevent_name.startswith('HCI_') and subevent_name.endswith('_EVENT')
        }

    @classmethod
    def register_subevents(cls, symbols: dict[str, Any]) -> None:
        cls.subevent_names.update(cls.subevent_map(symbols))

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        """Factory method for subclasses (the subevent code has already been parsed)"""
        event = cls(**HCI_Object.dict_from_bytes(parameters, 1, cls.fields))
        event.parameters = parameters
        return event

    def __init__(
        self,
        parameters: bytes | None = None,
        *,
        subevent_code: int | None = None,
        **kwargs,
    ) -> None:
        if subevent_code is not None:
            self.subevent_code = subevent_code
        if parameters is None and self.fields and kwargs:
            parameters = bytes([self.subevent_code]) + HCI_Object.dict_to_bytes(
                kwargs, self.fields
            )
        super().__init__(parameters, **kwargs)

        # Override the name in order to adopt the subevent name instead
        self.name = self.subevent_name(self.subevent_code)


# -----------------------------------------------------------------------------
class HCI_LE_Meta_Event(HCI_Extended_Event):
    '''
    See Bluetooth spec @ 7.7.65 LE Meta Event
    '''

    event_code: int = HCI_LE_META_EVENT
    subevent_classes = {}

    @staticmethod
    def subevent_map(symbols: dict[str, Any]) -> dict[int, str]:
        return {
            subevent_code: subevent_name
            for (subevent_name, subevent_code) in symbols.items()
            if subevent_name.startswith('HCI_LE_') and subevent_name.endswith('_EVENT')
        }


HCI_LE_Meta_Event.register_subevents(vars(_constants))


# -----------------------------------------------------------------------------
@HCI_Event.event
@dataclasses.dataclass
class HCI_Vendor_Event(HCI_Event):
    '''
    See Bluetooth spec @ 5.4.4 HCI Event packet
    '''

    data: bytes = field(metadata=metadata("*"))


__all__ = [
    'HCI_AsyncCommand',
    'HCI_Command',
    'HCI_CustomPacket',
    'HCI_Dataclass_Object',
    'HCI_Event',
    'HCI_Extended_Event',
    'HCI_GenericReturnParameters',
    'HCI_GenericStatusReturnParameters',
    'HCI_LE_Meta_Event',
    'HCI_Object',
    'HCI_Packet',
    'HCI_ReturnParameters',
    'HCI_StatusAndConnectionHandleReturnParameters',
    'HCI_StatusReturnParameters',
    'HCI_SyncCommand',
    'HCI_Vendor_Event',
    'InvalidIsoDataError',
]
