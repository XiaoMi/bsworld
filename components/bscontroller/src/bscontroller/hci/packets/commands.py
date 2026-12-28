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


"""HCI command and return-parameter packet definitions."""

from __future__ import annotations

import dataclasses
import functools
import struct
from collections.abc import Iterable, Sequence
from dataclasses import field
from typing import ClassVar, Self

from bscontroller.address import Address, OwnAddressType
from bscontroller.address import PrivacyMode as _PrivacyMode
from bscontroller.colors import color
from bscontroller.errors import InvalidPacketError
from bscontroller.serialization import (
    SpecableEnum,
    SpecableFlag,
    bit_flags_to_strings,
    metadata,
)

from .codec import (
    HCI_AsyncCommand,
    HCI_Command,
    HCI_Object,
    HCI_StatusAndConnectionHandleReturnParameters,
    HCI_StatusReturnParameters,
    HCI_SyncCommand,
)
from .constants import (
    CS_ROLE_MASK_SPEC,
    CS_ROLE_SPEC,
    CS_SNR_SPEC,
    CS_SYNC_PHY_SPEC,
    CS_SYNC_PHY_SUPPORTED_SPEC,
    HCI_LE_EXTENDED_CREATE_CONNECTION_COMMAND,
    HCI_LE_EXTENDED_CREATE_CONNECTION_V2_COMMAND,
    HCI_LE_GENERATE_DHKEY_V2_COMMAND,
    HCI_LE_PHY_BIT_NAMES,
    HCI_LE_SET_EXTENDED_ADVERTISING_PARAMETERS_V2_COMMAND,
    HCI_LE_SET_EXTENDED_SCAN_PARAMETERS_COMMAND,
    RTT_TYPE_SPEC,
    STATUS_SPEC,
    CodecID,
    CodingFormat,
    CteType,
    Phy,
    PhyBit,
    SpecificationVersion,
)


@HCI_Command.command
@dataclasses.dataclass
class HCI_Disconnect_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.1.6 Disconnect Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    reason: int = field(metadata=metadata(STATUS_SPEC))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_Read_Remote_Version_Information_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.1.23 Read Remote Version Information Command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Set_Event_Mask_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.3.1 Set Event Mask Command
    '''

    event_mask: bytes = field(metadata=metadata(8))

    @staticmethod
    def mask(event_codes: Iterable[int]) -> bytes:
        '''
        Compute the event mask value for a list of events.
        '''
        # NOTE: this implementation takes advantage of the fact that as of version 5.4
        # of the core specification, the bit number for each event code is equal to one
        # less than the event code.
        # If future versions of the specification deviate from that, a different
        # implementation would be needed.
        return sum((1 << event_code - 1) for event_code in event_codes).to_bytes(
            8, 'little'
        )


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Reset_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.3.2 Reset Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Connection_Accept_Timeout_ReturnParameters(HCI_StatusReturnParameters):
    connection_accept_timeout: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_Read_Connection_Accept_Timeout_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_Connection_Accept_Timeout_Command(
    HCI_SyncCommand[HCI_Read_Connection_Accept_Timeout_ReturnParameters]
):
    """Core Vol 4, Part E, 7.3.13: Read Connection Accept Timeout."""


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Write_Connection_Accept_Timeout_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.3.14 Write Connection Accept Timeout Command
    '''

    connection_accept_timeout: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Automatic_Flush_Timeout_ReturnParameters(
    HCI_StatusAndConnectionHandleReturnParameters
):
    flush_timeout: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_Read_Automatic_Flush_Timeout_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_Automatic_Flush_Timeout_Command(
    HCI_SyncCommand[HCI_Read_Automatic_Flush_Timeout_ReturnParameters]
):
    """Read Automatic Flush Timeout (Core Vol 4, Part E, 7.3.29)."""

    connection_handle: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_Write_Automatic_Flush_Timeout_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    """Write Automatic Flush Timeout (Core Vol 4, Part E, 7.3.30)."""

    connection_handle: int = field(metadata=metadata(2))
    flush_timeout: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Set_Controller_To_Host_Flow_Control_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.3.38 Set Controller To Host Flow Control command
    '''

    flow_control_enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Host_Buffer_Size_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.3.39 Host Buffer Size Command
    '''

    host_acl_data_packet_length: int = field(metadata=metadata(2))
    host_synchronous_data_packet_length: int = field(metadata=metadata(1))
    host_total_num_acl_data_packets: int = field(metadata=metadata(2))
    host_total_num_synchronous_data_packets: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Host_Number_Of_Completed_Packets_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.3.40 Host Number Of Completed Packets Command

    Normally no event follows; only invalid parameters get a Command Complete.
    '''

    connection_handles: Sequence[int] = field(metadata=metadata(2, list_begin=True))
    host_num_completed_packets: Sequence[int] = field(
        metadata=metadata(2, list_end=True)
    )


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Default_Erroneous_Data_ReturnParameters(HCI_StatusReturnParameters):
    erroneous_data_reporting: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Set_Event_Mask_Page_2_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.3.69 Set Event Mask Page 2 Command
    '''

    event_mask_page_2: bytes = field(metadata=metadata(8))

    @staticmethod
    def mask(event_codes: Iterable[int]) -> bytes:
        '''
        Compute the event mask value for a list of events.
        '''
        # NOTE: this implementation takes advantage of the fact that as of version 6.0
        # of the core specification, the bit number for each event code is equal to 64
        # less than the event code.
        # If future versions of the specification deviate from that, a different
        # implementation would be needed.
        return sum((1 << event_code - 64) for event_code in event_codes).to_bytes(
            8, 'little'
        )


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Authenticated_Payload_Timeout_ReturnParameters(
    HCI_StatusAndConnectionHandleReturnParameters
):
    authenticated_payload_timeout: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_Read_Authenticated_Payload_Timeout_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_Authenticated_Payload_Timeout_Command(
    HCI_SyncCommand[HCI_Read_Authenticated_Payload_Timeout_ReturnParameters]
):
    """Core Vol 4, Part E, 7.3.93."""

    connection_handle: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_Write_Authenticated_Payload_Timeout_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.3.94 Write Authenticated Payload Timeout Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    authenticated_payload_timeout: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_Configure_Data_Path_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.3.101 Configure Data Path Command
    '''

    class DataPathDirection(SpecableEnum):
        INPUT = 0x00
        OUTPUT = 0x01

    data_path_direction: DataPathDirection = field(metadata=metadata(1))
    data_path_id: int = field(metadata=metadata(1))
    vendor_specific_config: bytes = field(metadata=metadata('*'))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Local_Version_Information_ReturnParameters(HCI_StatusReturnParameters):
    hci_version: int = field(metadata=SpecificationVersion.type_metadata(1))
    hci_subversion: int = field(metadata=metadata(2))
    lmp_version: int = field(metadata=SpecificationVersion.type_metadata(1))
    company_identifier: int = field(metadata=metadata(2))
    lmp_subversion: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_Read_Local_Version_Information_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_Local_Version_Information_Command(
    HCI_SyncCommand[HCI_Read_Local_Version_Information_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.4.1 Read Local Version Information Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Local_Supported_Commands_ReturnParameters(HCI_StatusReturnParameters):
    supported_commands: bytes = field(metadata=metadata(64))


@HCI_SyncCommand.sync_command(HCI_Read_Local_Supported_Commands_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_Local_Supported_Commands_Command(
    HCI_SyncCommand[HCI_Read_Local_Supported_Commands_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.4.2 Read Local Supported Commands Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Local_Supported_Features_ReturnParameters(HCI_StatusReturnParameters):
    lmp_features: bytes = field(metadata=metadata(8))


@HCI_SyncCommand.sync_command(HCI_Read_Local_Supported_Features_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_Local_Supported_Features_Command(
    HCI_SyncCommand[HCI_Read_Local_Supported_Features_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.4.3 Read Local Supported Features Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_BD_ADDR_ReturnParameters(HCI_StatusReturnParameters):
    bd_addr: Address = field(metadata=metadata(Address.parse_address))


@HCI_SyncCommand.sync_command(HCI_Read_BD_ADDR_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_BD_ADDR_Command(HCI_SyncCommand[HCI_Read_BD_ADDR_ReturnParameters]):
    '''
    See Bluetooth spec @ 7.4.6 Read BD_ADDR Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_Local_Supported_Codecs_V2_ReturnParameters(HCI_StatusReturnParameters):
    class Transport(SpecableFlag):
        BR_EDR_ACL = 1 << 0
        BR_EDR_SCO = 1 << 1
        LE_CIS = 1 << 2
        LE_BIS = 1 << 3

    standard_codec_ids: Sequence[CodecID] = field(
        metadata=CodecID.type_metadata(1, list_begin=True)
    )
    standard_codec_transports: Sequence[Transport] = field(
        metadata=Transport.type_metadata(1, list_end=True)
    )
    vendor_specific_codec_ids: Sequence[int] = field(
        metadata=metadata(4, list_begin=True)
    )
    vendor_specific_codec_transports: Sequence[Transport] = field(
        metadata=Transport.type_metadata(1, list_end=True)
    )


@HCI_SyncCommand.sync_command(HCI_Read_Local_Supported_Codecs_V2_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_Local_Supported_Codecs_V2_Command(
    HCI_SyncCommand[HCI_Read_Local_Supported_Codecs_V2_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.4.8 Read Local Supported Codecs Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_Read_RSSI_ReturnParameters(HCI_StatusReturnParameters):
    handle: int = field(metadata=metadata(2))
    rssi: int = field(metadata=metadata(-1))


@HCI_SyncCommand.sync_command(HCI_Read_RSSI_ReturnParameters)
@dataclasses.dataclass
class HCI_Read_RSSI_Command(HCI_SyncCommand[HCI_Read_RSSI_ReturnParameters]):
    '''
    See Bluetooth spec @ 7.5.4 Read RSSI Command
    '''

    handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Event_Mask_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.1 LE Set Event Mask Command
    '''

    le_event_mask: bytes = field(metadata=metadata(8))

    @staticmethod
    def mask(event_codes: Iterable[int]) -> bytes:
        '''
        Compute the event mask value for a list of events.
        '''
        # NOTE: this implementation takes advantage of the fact that as of version 5.4
        # of the core specification, the bit number for each event code is equal to one
        # less than the event code.
        # If future versions of the specification deviate from that, a different
        # implementation would be needed.
        return sum((1 << event_code - 1) for event_code in event_codes).to_bytes(
            8, 'little'
        )


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Buffer_Size_ReturnParameters(HCI_StatusReturnParameters):
    le_acl_data_packet_length: int = field(metadata=metadata(2))
    total_num_le_acl_data_packets: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Buffer_Size_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Buffer_Size_Command(
    HCI_SyncCommand[HCI_LE_Read_Buffer_Size_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.2 LE Read Buffer Size Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Buffer_Size_V2_ReturnParameters(HCI_StatusReturnParameters):
    le_acl_data_packet_length: int = field(metadata=metadata(2))
    total_num_le_acl_data_packets: int = field(metadata=metadata(1))
    iso_data_packet_length: int = field(metadata=metadata(2))
    total_num_iso_data_packets: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Buffer_Size_V2_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Buffer_Size_V2_Command(
    HCI_SyncCommand[HCI_LE_Read_Buffer_Size_V2_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.2 LE Read Buffer Size V2 Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Local_Supported_Features_ReturnParameters(HCI_StatusReturnParameters):
    le_features: bytes = field(metadata=metadata(8))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Local_Supported_Features_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Local_Supported_Features_Command(
    HCI_SyncCommand[HCI_LE_Read_Local_Supported_Features_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.3 LE Read Local Supported Features Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Random_Address_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.4 LE Set Random Address Command
    '''

    random_address: Address = field(
        metadata=metadata(
            lambda data, offset: Address.parse_address_with_type(
                data, offset, Address.RANDOM_DEVICE_ADDRESS
            )
        )
    )


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Advertising_Parameters_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.5 LE Set Advertising Parameters Command
    '''

    class AdvertisingType(SpecableEnum):
        ADV_IND = 0x00
        ADV_DIRECT_IND = 0x01
        ADV_SCAN_IND = 0x02
        ADV_NONCONN_IND = 0x03
        ADV_DIRECT_IND_LOW_DUTY = 0x04

    advertising_interval_min: int = field(metadata=metadata(2))
    advertising_interval_max: int = field(metadata=metadata(2))
    advertising_type: int = field(metadata=AdvertisingType.type_metadata(1))
    own_address_type: int = field(metadata=OwnAddressType.type_metadata(1))
    peer_address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    peer_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    advertising_channel_map: int = field(metadata=metadata(1))
    advertising_filter_policy: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Advertising_Physical_Channel_Tx_Power_ReturnParameters(
    HCI_StatusReturnParameters
):
    tx_power_level: int = field(metadata=metadata(-1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Read_Advertising_Physical_Channel_Tx_Power_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Read_Advertising_Physical_Channel_Tx_Power_Command(
    HCI_SyncCommand[HCI_LE_Read_Advertising_Physical_Channel_Tx_Power_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.6 LE Read Advertising Physical Channel Tx Power Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Advertising_Data_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.7 LE Set Advertising Data Command
    '''

    advertising_data: bytes = field(
        metadata=metadata(
            {
                'parser': functools.partial(
                    HCI_Object.parse_length_prefixed_bytes, padded_size=32
                ),
                'serializer': functools.partial(
                    HCI_Object.serialize_length_prefixed_bytes, padded_size=32
                ),
            }
        )
    )


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Scan_Response_Data_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.8 LE Set Scan Response Data Command
    '''

    scan_response_data: bytes = field(
        metadata=metadata(
            {
                'parser': functools.partial(
                    HCI_Object.parse_length_prefixed_bytes, padded_size=32
                ),
                'serializer': functools.partial(
                    HCI_Object.serialize_length_prefixed_bytes, padded_size=32
                ),
            }
        )
    )


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Advertising_Enable_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.9 LE Set Advertising Enable Command
    '''

    advertising_enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Scan_Parameters_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.10 LE Set Scan Parameters Command
    '''

    le_scan_type: int = field(metadata=metadata(1))
    le_scan_interval: int = field(metadata=metadata(2))
    le_scan_window: int = field(metadata=metadata(2))
    own_address_type: int = field(metadata=OwnAddressType.type_metadata(1))
    scanning_filter_policy: int = field(metadata=metadata(1))

    PASSIVE_SCANNING = 0
    ACTIVE_SCANNING = 1

    BASIC_UNFILTERED_POLICY = 0x00
    BASIC_FILTERED_POLICY = 0x01
    EXTENDED_UNFILTERED_POLICY = 0x02
    EXTENDED_FILTERED_POLICY = 0x03


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Scan_Enable_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.11 LE Set Scan Enable Command
    '''

    le_scan_enable: int = field(metadata=metadata(1))
    filter_duplicates: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Create_Connection_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.12 LE Create Connection Command
    '''

    le_scan_interval: int = field(metadata=metadata(2))
    le_scan_window: int = field(metadata=metadata(2))
    initiator_filter_policy: int = field(metadata=metadata(1))
    peer_address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    peer_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    own_address_type: int = field(metadata=OwnAddressType.type_metadata(1))
    connection_interval_min: int = field(metadata=metadata(2))
    connection_interval_max: int = field(metadata=metadata(2))
    max_latency: int = field(metadata=metadata(2))
    supervision_timeout: int = field(metadata=metadata(2))
    min_ce_length: int = field(metadata=metadata(2))
    max_ce_length: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Create_Connection_Cancel_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.13 LE Create Connection Cancel Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Filter_Accept_List_Size_ReturnParameters(HCI_StatusReturnParameters):
    filter_accept_list_size: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Filter_Accept_List_Size_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Filter_Accept_List_Size_Command(
    HCI_SyncCommand[HCI_LE_Read_Filter_Accept_List_Size_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.14 LE Read Filter Accept List Size Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Clear_Filter_Accept_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.15 LE Clear Filter Accept List Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Add_Device_To_Filter_Accept_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.16 LE Add Device To Filter Accept List Command
    '''

    address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    address: Address = field(metadata=metadata(Address.parse_address_preceded_by_type))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remove_Device_From_Filter_Accept_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.17 LE Remove Device From Filter Accept List Command
    '''

    address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    address: Address = field(metadata=metadata(Address.parse_address_preceded_by_type))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Connection_Update_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.18 LE Connection Update Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    connection_interval_min: int = field(metadata=metadata(2))
    connection_interval_max: int = field(metadata=metadata(2))
    max_latency: int = field(metadata=metadata(2))
    supervision_timeout: int = field(metadata=metadata(2))
    min_ce_length: int = field(metadata=metadata(2))
    max_ce_length: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Read_Remote_Features_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.21 LE Read Remote Features Command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Modify_Sleep_Clock_Accuracy_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''See Bluetooth spec @ 7.8.94 LE Modify Sleep Clock Accuracy Command.'''

    action: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Request_Peer_SCA_Command(HCI_AsyncCommand):
    '''See Bluetooth spec @ 7.8.108 LE Request Peer SCA Command.'''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Host_Channel_Classification_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    """See Bluetooth spec @ 7.8.19 LE Set Host Channel Classification."""

    channel_map: bytes = field(metadata=metadata(5))


@dataclasses.dataclass
class HCI_LE_Read_Channel_Map_ReturnParameters(
    HCI_StatusAndConnectionHandleReturnParameters
):
    channel_map: bytes = field(metadata=metadata(5))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Channel_Map_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Channel_Map_Command(
    HCI_SyncCommand[HCI_LE_Read_Channel_Map_ReturnParameters]
):
    """See Bluetooth spec @ 7.8.20 LE Read Channel Map."""

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Encrypt_ReturnParameters(HCI_StatusReturnParameters):
    encrypted_data: bytes = field(metadata=metadata(16))


@HCI_SyncCommand.sync_command(HCI_LE_Encrypt_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Encrypt_Command(HCI_SyncCommand[HCI_LE_Encrypt_ReturnParameters]):
    """See Bluetooth spec @ 7.8.22 LE Encrypt."""

    key: bytes = field(metadata=metadata(16))
    plaintext_data: bytes = field(metadata=metadata(16))


@dataclasses.dataclass
class HCI_LE_Rand_ReturnParameters(HCI_StatusReturnParameters):
    random_number: bytes = field(metadata=metadata(8))


@HCI_SyncCommand.sync_command(HCI_LE_Rand_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Rand_Command(HCI_SyncCommand[HCI_LE_Rand_ReturnParameters]):
    """
    See Bluetooth spec @ 7.8.23 LE Rand Command
    """


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Enable_Encryption_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.24 LE Enable Encryption Command
    (renamed from "LE Start Encryption Command" in version prior to 5.2 of the
    specification)
    '''

    connection_handle: int = field(metadata=metadata(2))
    random_number: bytes = field(metadata=metadata(8))
    encrypted_diversifier: int = field(metadata=metadata(2))
    long_term_key: bytes = field(metadata=metadata(16))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Long_Term_Key_Request_Reply_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.25 LE Long Term Key Request Reply Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    long_term_key: bytes = field(metadata=metadata(16))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Long_Term_Key_Request_Negative_Reply_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.26 LE Long Term Key Request Negative Reply Command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Supported_States_ReturnParameters(HCI_StatusReturnParameters):
    le_states: bytes = field(metadata=metadata(8))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Supported_States_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Supported_States_Command(
    HCI_SyncCommand[HCI_LE_Read_Supported_States_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.27 LE Read Supported States Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remote_Connection_Parameter_Request_Reply_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.31 LE Remote Connection Parameter Request Reply Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    interval_min: int = field(metadata=metadata(2))
    interval_max: int = field(metadata=metadata(2))
    max_latency: int = field(metadata=metadata(2))
    timeout: int = field(metadata=metadata(2))
    min_ce_length: int = field(metadata=metadata(2))
    max_ce_length: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remote_Connection_Parameter_Request_Negative_Reply_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.32 LE Remote Connection Parameter Request Negative Reply
    Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    reason: int = field(metadata=metadata(STATUS_SPEC))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Data_Length_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.33 LE Set Data Length Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    tx_octets: int = field(metadata=metadata(2))
    tx_time: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Suggested_Default_Data_Length_ReturnParameters(
    HCI_StatusReturnParameters
):
    suggested_max_tx_octets: int = field(metadata=metadata(2))
    suggested_max_tx_time: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(
    HCI_LE_Read_Suggested_Default_Data_Length_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Read_Suggested_Default_Data_Length_Command(
    HCI_SyncCommand[HCI_LE_Read_Suggested_Default_Data_Length_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.34 LE Read Suggested Default Data Length Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Write_Suggested_Default_Data_Length_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.35 LE Write Suggested Default Data Length Command
    '''

    suggested_max_tx_octets: int = field(metadata=metadata(2))
    suggested_max_tx_time: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Read_Local_P_256_Public_Key_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.36 LE Read Local P-256 Public Key command
    '''


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Generate_DHKey_Command(HCI_AsyncCommand):
    """Core Vol 4, Part E, 7.8.37: LE Generate DHKey [v1]."""

    key_x_coordinate: bytes = field(metadata=metadata(32))
    key_y_coordinate: bytes = field(metadata=metadata(32))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Generate_DHKey_V2_Command(HCI_LE_Generate_DHKey_Command):
    """Core Vol 4, Part E, 7.8.37: LE Generate DHKey [v2]."""

    name = 'HCI_LE_GENERATE_DHKEY_V2_COMMAND'
    op_code = HCI_LE_GENERATE_DHKEY_V2_COMMAND

    key_type: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Add_Device_To_Resolving_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.38 LE Add Device To Resolving List Command
    '''

    peer_identity_address_type: int = field(
        metadata=metadata(Address.ADDRESS_TYPE_SPEC)
    )
    peer_identity_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    peer_irk: bytes = field(metadata=metadata(16))
    local_irk: bytes = field(metadata=metadata(16))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Clear_Resolving_List_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.40 LE Clear Resolving List Command
    '''


@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remove_Device_From_Resolving_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    """Core Vol 4, Part E, 7.8.39: identify a resolving record by address/type."""

    peer_identity_address_type: int = field(metadata=metadata(1))
    peer_identity_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )


@dataclasses.dataclass
class HCI_LE_Read_Peer_Resolvable_Address_ReturnParameters(HCI_StatusReturnParameters):
    peer_resolvable_address: Address = field(
        metadata=metadata(Address.parse_random_address)
    )


@HCI_SyncCommand.sync_command(HCI_LE_Read_Peer_Resolvable_Address_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Peer_Resolvable_Address_Command(
    HCI_SyncCommand[HCI_LE_Read_Peer_Resolvable_Address_ReturnParameters]
):
    """Core Vol 4, Part E, 7.8.42."""

    peer_identity_address_type: int = field(metadata=metadata(1))
    peer_identity_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )


@dataclasses.dataclass
class HCI_LE_Read_Local_Resolvable_Address_ReturnParameters(HCI_StatusReturnParameters):
    local_resolvable_address: Address = field(
        metadata=metadata(Address.parse_random_address)
    )


@HCI_SyncCommand.sync_command(HCI_LE_Read_Local_Resolvable_Address_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Local_Resolvable_Address_Command(
    HCI_SyncCommand[HCI_LE_Read_Local_Resolvable_Address_ReturnParameters]
):
    """Core Vol 4, Part E, 7.8.43."""

    peer_identity_address_type: int = field(metadata=metadata(1))
    peer_identity_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )


@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Resolvable_Private_Address_Timeout_V2_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    """Core Vol 4, Part E: independently bound each RPA generation period."""

    rpa_timeout_min: int = field(metadata=metadata(2))
    rpa_timeout_max: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Decision_Data_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    """Core Vol 4, Part E, 7.8.144: one decision payload, at most eight octets."""

    advertising_handle: int = field(metadata=metadata(1))
    decision_type_flags: int = field(metadata=metadata(1))
    decision_data: bytes = field(metadata=metadata('v'))


@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Decision_Instructions_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    """Core Vol 4, Part E, 7.8.145: atomically replace grouped decision tests."""

    test_flags: Sequence[int] = field(metadata=metadata(1, list_begin=True))
    test_fields: Sequence[int] = field(metadata=metadata(1))
    test_parameters: Sequence[bytes] = field(metadata=metadata(16, list_end=True))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Add_Device_To_Monitored_Advertisers_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.146 LE Add Device To Monitored Advertisers List Command
    '''

    address_type: int = field(metadata=metadata(1))
    address: Address = field(metadata=metadata(Address.parse_address_preceded_by_type))
    rssi_low_threshold: int = field(metadata=metadata(-1))
    rssi_high_threshold: int = field(metadata=metadata(-1))
    timeout: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remove_Device_From_Monitored_Advertisers_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.147 LE Remove Device From Monitored Advertisers List
    Command
    '''

    address_type: int = field(metadata=metadata(1))
    address: Address = field(metadata=metadata(Address.parse_address_preceded_by_type))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Clear_Monitored_Advertisers_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.148 LE Clear Monitored Advertisers List Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Enable_Monitoring_Advertisers_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.149 LE Enable Monitoring Advertisers Command
    '''

    enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Monitored_Advertisers_List_Size_ReturnParameters(
    HCI_StatusReturnParameters
):
    number: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Read_Monitored_Advertisers_List_Size_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Read_Monitored_Advertisers_List_Size_Command(
    HCI_SyncCommand[HCI_LE_Read_Monitored_Advertisers_List_Size_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.150 LE Read Monitored Advertisers List Size Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Resolving_List_Size_ReturnParameters(HCI_StatusReturnParameters):
    resolving_list_size: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Resolving_List_Size_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Resolving_List_Size_Command(
    HCI_SyncCommand[HCI_LE_Read_Resolving_List_Size_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.41 LE Read Resolving List Size command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Address_Resolution_Enable_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.44 LE Set Address Resolution Enable Command
    '''

    address_resolution_enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Resolvable_Private_Address_Timeout_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.45 LE Set Resolvable Private Address Timeout Command
    '''

    rpa_timeout: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Maximum_Data_Length_ReturnParameters(HCI_StatusReturnParameters):
    supported_max_tx_octets: int = field(metadata=metadata(2))
    supported_max_tx_time: int = field(metadata=metadata(2))
    supported_max_rx_octets: int = field(metadata=metadata(2))
    supported_max_rx_time: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Maximum_Data_Length_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Maximum_Data_Length_Command(
    HCI_SyncCommand[HCI_LE_Read_Maximum_Data_Length_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.46 LE Read Maximum Data Length Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_PHY_ReturnParameters(HCI_StatusAndConnectionHandleReturnParameters):
    tx_phy: Phy = field(metadata=Phy.type_metadata(1))
    rx_phy: Phy = field(metadata=Phy.type_metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_Read_PHY_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_PHY_Command(HCI_SyncCommand[HCI_LE_Read_PHY_ReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.47 LE Read PHY Command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Default_PHY_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.48 LE Set Default PHY Command
    '''

    class AnyPhy(SpecableFlag):
        ANY_TX = 0
        ANY_RX = 1

    all_phys: int = field(metadata=AnyPhy.type_metadata(1))
    tx_phys: int = field(metadata=PhyBit.type_metadata(1))
    rx_phys: int = field(metadata=PhyBit.type_metadata(1))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Set_PHY_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.49 LE Set PHY Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    all_phys: int = field(
        metadata=HCI_LE_Set_Default_PHY_Command.AnyPhy.type_metadata(1)
    )
    tx_phys: int = field(metadata=PhyBit.type_metadata(1))
    rx_phys: int = field(metadata=PhyBit.type_metadata(1))
    phy_options: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Advertising_Set_Random_Address_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.52 LE Set Advertising Set Random Address Command
    '''

    advertising_handle: int = field(metadata=metadata(1))
    random_address: Address = field(
        metadata=metadata(
            lambda data, offset: Address.parse_address_with_type(
                data, offset, Address.RANDOM_DEVICE_ADDRESS
            )
        )
    )


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Set_Extended_Advertising_Parameters_ReturnParameters(
    HCI_StatusReturnParameters
):
    selected_tx_power: int = field(metadata=metadata(-1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Set_Extended_Advertising_Parameters_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Set_Extended_Advertising_Parameters_Command(
    HCI_SyncCommand[HCI_LE_Set_Extended_Advertising_Parameters_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.53 LE Set Extended Advertising Parameters Command
    '''

    TX_POWER_NO_PREFERENCE = 0x7F
    SHOULD_NOT_FRAGMENT = 0x01

    class AdvertisingProperties(SpecableFlag):
        CONNECTABLE_ADVERTISING = 1 << 0
        SCANNABLE_ADVERTISING = 1 << 1
        DIRECTED_ADVERTISING = 1 << 2
        HIGH_DUTY_CYCLE_DIRECTED_CONNECTABLE_ADVERTISING = 1 << 3
        USE_LEGACY_ADVERTISING_PDUS = 1 << 4
        ANONYMOUS_ADVERTISING = 1 << 5
        INCLUDE_TX_POWER = 1 << 6
        # Core, Vol 4, Part E, 7.8.53: decision-based advertising properties.
        USE_DECISION_PDUS = 1 << 7
        INCLUDE_ADVA_IN_DECISION_PDUS = 1 << 8
        INCLUDE_ADI_IN_DECISION_PDUS = 1 << 9

        def __str__(self) -> str:
            return '|'.join(
                flag.name
                for flag in (
                    HCI_LE_Set_Extended_Advertising_Parameters_Command
                ).AdvertisingProperties
                if self.value & flag.value and flag.name is not None
            )

    class ChannelMap(SpecableFlag):
        CHANNEL_37 = 1 << 0
        CHANNEL_38 = 1 << 1
        CHANNEL_39 = 1 << 2

        def __str__(self) -> str:
            return '|'.join(
                flag.name
                for flag in (
                    HCI_LE_Set_Extended_Advertising_Parameters_Command
                ).ChannelMap
                if self.value & flag.value and flag.name is not None
            )

    advertising_handle: int = field(metadata=metadata(1))
    advertising_event_properties: int = field(
        metadata=AdvertisingProperties.type_metadata(2)
    )
    primary_advertising_interval_min: int = field(metadata=metadata(3))
    primary_advertising_interval_max: int = field(metadata=metadata(3))
    primary_advertising_channel_map: int = field(metadata=ChannelMap.type_metadata(1))
    own_address_type: int = field(metadata=OwnAddressType.type_metadata(1))
    peer_address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    peer_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    advertising_filter_policy: int = field(metadata=metadata(1))
    advertising_tx_power: int = field(metadata=metadata(-1))
    primary_advertising_phy: int = field(metadata=Phy.type_metadata(1))
    secondary_advertising_max_skip: int = field(metadata=metadata(1))
    secondary_advertising_phy: int = field(metadata=Phy.type_metadata(1))
    advertising_sid: int = field(metadata=metadata(1))
    scan_request_notification_enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(
    HCI_LE_Set_Extended_Advertising_Parameters_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Set_Extended_Advertising_Parameters_V2_Command(
    HCI_LE_Set_Extended_Advertising_Parameters_Command
):
    """LE Set Extended Advertising Parameters [v2] (Core Vol 4, Part E, 7.8.53)."""

    name = 'HCI_LE_SET_EXTENDED_ADVERTISING_PARAMETERS_V2_COMMAND'
    op_code = HCI_LE_SET_EXTENDED_ADVERTISING_PARAMETERS_V2_COMMAND

    primary_advertising_phy_options: int = field(metadata=metadata(1))
    secondary_advertising_phy_options: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Extended_Advertising_Data_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.54 LE Set Extended Advertising Data Command
    '''

    class Operation(SpecableEnum):
        INTERMEDIATE_FRAGMENT = 0x00
        FIRST_FRAGMENT = 0x01
        LAST_FRAGMENT = 0x02
        COMPLETE_DATA = 0x03
        UNCHANGED_DATA = 0x04

    advertising_handle: int = field(metadata=metadata(1))
    operation: int = field(metadata=Operation.type_metadata(1))
    fragment_preference: int = field(metadata=metadata(1))
    advertising_data: bytes = field(metadata=metadata("v"))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Extended_Scan_Response_Data_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.55 LE Set Extended Scan Response Data Command
    '''

    advertising_handle: int = field(metadata=metadata(1))
    operation: int = field(
        metadata=HCI_LE_Set_Extended_Advertising_Data_Command.Operation.type_metadata(1)
    )
    fragment_preference: int = field(metadata=metadata(1))
    scan_response_data: bytes = field(metadata=metadata("v"))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Extended_Advertising_Enable_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.56 LE Set Extended Advertising Enable Command
    '''

    enable: int = field(metadata=metadata(1))
    advertising_handles: Sequence[int] = field(metadata=metadata(1, list_begin=True))
    durations: Sequence[int] = field(metadata=metadata(2))
    max_extended_advertising_events: Sequence[int] = field(
        metadata=metadata(1, list_end=True)
    )


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Maximum_Advertising_Data_Length_ReturnParameters(
    HCI_StatusReturnParameters
):
    max_advertising_data_length: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(
    HCI_LE_Read_Maximum_Advertising_Data_Length_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Read_Maximum_Advertising_Data_Length_Command(
    HCI_SyncCommand[HCI_LE_Read_Maximum_Advertising_Data_Length_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.57 LE Read Maximum Advertising Data Length Command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Number_Of_Supported_Advertising_Sets_ReturnParameters(
    HCI_StatusReturnParameters
):
    num_supported_advertising_sets: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Read_Number_Of_Supported_Advertising_Sets_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Read_Number_Of_Supported_Advertising_Sets_Command(
    HCI_SyncCommand[HCI_LE_Read_Number_Of_Supported_Advertising_Sets_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.58 LE Read Number of Supported Advertising Sets Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remove_Advertising_Set_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.59 LE Remove Advertising Set Command
    '''

    advertising_handle: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Clear_Advertising_Sets_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.60 LE Clear Advertising Sets Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Parameters_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.61 LE Set Periodic Advertising Parameters command
    '''

    advertising_handle: int = field(metadata=metadata(1))
    periodic_advertising_interval_min: int = field(metadata=metadata(2))
    periodic_advertising_interval_max: int = field(metadata=metadata(2))
    periodic_advertising_properties: int = field(metadata=metadata(2))

    class Properties(SpecableFlag):
        INCLUDE_TX_POWER = 1 << 6


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Parameters_V2_ReturnParameters(
    HCI_StatusReturnParameters
):
    advertising_handle: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Set_Periodic_Advertising_Parameters_V2_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Parameters_V2_Command(
    HCI_SyncCommand[HCI_LE_Set_Periodic_Advertising_Parameters_V2_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.61 LE Set Periodic Advertising Parameters [v2] command
    '''

    advertising_handle: int = field(metadata=metadata(1))
    periodic_advertising_interval_min: int = field(metadata=metadata(2))
    periodic_advertising_interval_max: int = field(metadata=metadata(2))
    periodic_advertising_properties: int = field(metadata=metadata(2))
    num_subevents: int = field(metadata=metadata(1))
    subevent_interval: int = field(metadata=metadata(1))
    response_slot_delay: int = field(metadata=metadata(1))
    response_slot_spacing: int = field(metadata=metadata(1))
    num_response_slots: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Data_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.62 LE Set Periodic Advertising Data command
    '''

    advertising_handle: int = field(metadata=metadata(1))
    operation: int = field(
        metadata=HCI_LE_Set_Extended_Advertising_Data_Command.Operation.type_metadata(1)
    )
    advertising_data: bytes = field(metadata=metadata("v"))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Enable_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.63 LE Set Periodic Advertising Enable Command
    '''

    enable: int = field(metadata=metadata(1))
    advertising_handle: int = field(metadata=metadata(1))

    class Enable(SpecableFlag):
        ENABLE = 1 << 0
        INCLUDE_ADI = 1 << 1


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
class HCI_LE_Set_Extended_Scan_Parameters_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.64 LE Set Extended Scan Parameters Command
    '''

    PASSIVE_SCANNING = 0
    ACTIVE_SCANNING = 1

    BASIC_UNFILTERED_POLICY = 0x00
    BASIC_FILTERED_POLICY = 0x01
    EXTENDED_UNFILTERED_POLICY = 0x02
    EXTENDED_FILTERED_POLICY = 0x03

    op_code = HCI_LE_SET_EXTENDED_SCAN_PARAMETERS_COMMAND

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        own_address_type = parameters[0]
        scanning_filter_policy = parameters[1]
        scanning_phys = parameters[2]

        phy_bits_set = scanning_phys.bit_count()
        if len(parameters) != 3 + 5 * phy_bits_set:
            raise InvalidPacketError('expected one scan parameter record per PHY')
        scan_types = []
        scan_intervals = []
        scan_windows = []
        for i in range(phy_bits_set):
            scan_types.append(parameters[3 + (5 * i)])
            scan_intervals.append(
                struct.unpack_from('<H', parameters, 3 + (5 * i) + 1)[0]
            )
            scan_windows.append(
                struct.unpack_from('<H', parameters, 3 + (5 * i) + 3)[0]
            )

        return cls(
            own_address_type=own_address_type,
            scanning_filter_policy=scanning_filter_policy,
            scanning_phys=scanning_phys,
            scan_types=scan_types,
            scan_intervals=scan_intervals,
            scan_windows=scan_windows,
        )

    def __init__(
        self,
        own_address_type: int,
        scanning_filter_policy: int,
        scanning_phys: int,
        scan_types: Sequence[int],
        scan_intervals: Sequence[int],
        scan_windows: Sequence[int],
    ) -> None:
        super().__init__()
        self.own_address_type = own_address_type
        self.scanning_filter_policy = scanning_filter_policy
        self.scanning_phys = scanning_phys
        self.scan_types = list(scan_types)
        self.scan_intervals = list(scan_intervals)
        self.scan_windows = list(scan_windows)

        self.parameters = bytes(
            [own_address_type, scanning_filter_policy, scanning_phys]
        )
        phy_bits_set = bin(scanning_phys).count('1')
        for i in range(phy_bits_set):
            self.parameters += struct.pack(
                '<BHH', scan_types[i], scan_intervals[i], scan_windows[i]
            )

    def __str__(self):
        scanning_phys_strs = bit_flags_to_strings(
            self.scanning_phys, HCI_LE_PHY_BIT_NAMES
        )
        fields = [
            (
                'own_address_type:      ',
                Address.address_type_name(self.own_address_type),
            ),
            ('scanning_filter_policy:', self.scanning_filter_policy),
            ('scanning_phys:         ', ','.join(scanning_phys_strs)),
        ]
        for i, scanning_phy_str in enumerate(scanning_phys_strs):
            fields.append(
                (
                    f'{scanning_phy_str}.scan_type:    ',
                    (
                        'PASSIVE'
                        if self.scan_types[i] == self.PASSIVE_SCANNING
                        else 'ACTIVE'
                    ),
                )
            )
            fields.append(
                (f'{scanning_phy_str}.scan_interval:', self.scan_intervals[i])
            )
            fields.append((f'{scanning_phy_str}.scan_window:  ', self.scan_windows[i]))

        return (
            color(self.name, 'green')
            + ':\n'
            + '\n'.join(
                [
                    color('  ' + field[0], 'cyan') + ' ' + str(field[1])
                    for field in fields
                ]
            )
        )


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Extended_Scan_Enable_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.65 LE Set Extended Scan Enable Command
    '''

    enable: int = field(metadata=metadata(1))
    filter_duplicates: int = field(metadata=metadata(1))
    duration: int = field(metadata=metadata(2))
    period: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_Command.command
class HCI_LE_Extended_Create_Connection_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.66 LE Extended Create Connection Command
    '''

    op_code = HCI_LE_EXTENDED_CREATE_CONNECTION_COMMAND

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        initiator_filter_policy = parameters[0]
        own_address_type = parameters[1]
        peer_address_type = parameters[2]
        peer_address = Address.parse_address_preceded_by_type(parameters, 3)[1]
        initiating_phys = parameters[9]

        phy_bits_set = initiating_phys.bit_count()
        if len(parameters) != 10 + 16 * phy_bits_set:
            raise InvalidPacketError('expected one connection parameter record per PHY')

        def read_parameter_list(offset):
            return [
                struct.unpack_from('<H', parameters, offset + 16 * i)[0]
                for i in range(phy_bits_set)
            ]

        return cls(
            initiator_filter_policy=initiator_filter_policy,
            own_address_type=own_address_type,
            peer_address_type=peer_address_type,
            peer_address=peer_address,
            initiating_phys=initiating_phys,
            scan_intervals=read_parameter_list(10),
            scan_windows=read_parameter_list(12),
            connection_interval_mins=read_parameter_list(14),
            connection_interval_maxs=read_parameter_list(16),
            max_latencies=read_parameter_list(18),
            supervision_timeouts=read_parameter_list(20),
            min_ce_lengths=read_parameter_list(22),
            max_ce_lengths=read_parameter_list(24),
        )

    def __init__(
        self,
        initiator_filter_policy: int,
        own_address_type: int,
        peer_address_type: int,
        peer_address: Address,
        initiating_phys: int,
        scan_intervals: Sequence[int],
        scan_windows: Sequence[int],
        connection_interval_mins: Sequence[int],
        connection_interval_maxs: Sequence[int],
        max_latencies: Sequence[int],
        supervision_timeouts: Sequence[int],
        min_ce_lengths: Sequence[int],
        max_ce_lengths: Sequence[int],
    ):
        super().__init__()
        self.initiator_filter_policy = initiator_filter_policy
        self.own_address_type = own_address_type
        self.peer_address_type = peer_address_type
        self.peer_address = peer_address
        self.initiating_phys = initiating_phys
        self.scan_intervals = list(scan_intervals)
        self.scan_windows = list(scan_windows)
        self.connection_interval_mins = list(connection_interval_mins)
        self.connection_interval_maxs = list(connection_interval_maxs)
        self.max_latencies = list(max_latencies)
        self.supervision_timeouts = list(supervision_timeouts)
        self.min_ce_lengths = list(min_ce_lengths)
        self.max_ce_lengths = list(max_ce_lengths)

        self.parameters = (
            bytes([initiator_filter_policy, own_address_type, peer_address_type])
            + bytes(peer_address)
            + bytes([initiating_phys])
        )

        phy_bits_set = bin(initiating_phys).count('1')
        for i in range(phy_bits_set):
            self.parameters += struct.pack(
                '<HHHHHHHH',
                scan_intervals[i],
                scan_windows[i],
                connection_interval_mins[i],
                connection_interval_maxs[i],
                max_latencies[i],
                supervision_timeouts[i],
                min_ce_lengths[i],
                max_ce_lengths[i],
            )

    def __str__(self):
        initiating_phys_strs = bit_flags_to_strings(
            self.initiating_phys, HCI_LE_PHY_BIT_NAMES
        )
        fields = [
            ('initiator_filter_policy:', self.initiator_filter_policy),
            (
                'own_address_type:       ',
                OwnAddressType(self.own_address_type).name,
            ),
            (
                'peer_address_type:      ',
                Address.address_type_name(self.peer_address_type),
            ),
            ('peer_address:           ', str(self.peer_address)),
            ('initiating_phys:        ', ','.join(initiating_phys_strs)),
        ]
        for i, initiating_phys_str in enumerate(initiating_phys_strs):
            fields.append(
                (
                    f'{initiating_phys_str}.scan_interval:          ',
                    self.scan_intervals[i],
                )
            )
            fields.append(
                (
                    f'{initiating_phys_str}.scan_window:            ',
                    self.scan_windows[i],
                )
            )
            fields.append(
                (
                    f'{initiating_phys_str}.connection_interval_min:',
                    self.connection_interval_mins[i],
                )
            )
            fields.append(
                (
                    f'{initiating_phys_str}.connection_interval_max:',
                    self.connection_interval_maxs[i],
                )
            )
            fields.append(
                (
                    f'{initiating_phys_str}.max_latency:            ',
                    self.max_latencies[i],
                )
            )
            fields.append(
                (
                    f'{initiating_phys_str}.supervision_timeout:    ',
                    self.supervision_timeouts[i],
                )
            )
            fields.append(
                (
                    f'{initiating_phys_str}.min_ce_length:          ',
                    self.min_ce_lengths[i],
                )
            )
            fields.append(
                (
                    f'{initiating_phys_str}.max_ce_length:          ',
                    self.max_ce_lengths[i],
                )
            )

        return (
            color(self.name, 'green')
            + ':\n'
            + '\n'.join(
                [
                    color('  ' + field[0], 'cyan') + ' ' + str(field[1])
                    for field in fields
                ]
            )
        )


# -----------------------------------------------------------------------------
@HCI_Command.command
class HCI_LE_Extended_Create_Connection_V2_Command(
    HCI_LE_Extended_Create_Connection_Command
):
    '''
    See Bluetooth spec @ 7.8.66 LE Extended Create Connection [v2] Command

    Advertising_Handle and Subevent precede the [v1] parameters; both 0xFF
    select ordinary initiating.
    '''

    name = 'HCI_LE_EXTENDED_CREATE_CONNECTION_V2_COMMAND'
    op_code = HCI_LE_EXTENDED_CREATE_CONNECTION_V2_COMMAND

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        base = HCI_LE_Extended_Create_Connection_Command.from_parameters(parameters[2:])
        return cls(
            parameters[0],
            parameters[1],
            base.initiator_filter_policy,
            base.own_address_type,
            base.peer_address_type,
            base.peer_address,
            base.initiating_phys,
            base.scan_intervals,
            base.scan_windows,
            base.connection_interval_mins,
            base.connection_interval_maxs,
            base.max_latencies,
            base.supervision_timeouts,
            base.min_ce_lengths,
            base.max_ce_lengths,
        )

    def __init__(self, advertising_handle: int, subevent: int, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.advertising_handle = advertising_handle
        self.subevent = subevent
        self.parameters = bytes([advertising_handle, subevent]) + self.parameters

    def __str__(self):
        return (
            super().__str__()
            + '\n'
            + color('  advertising_handle:     ', 'cyan')
            + f' {self.advertising_handle}\n'
            + color('  subevent:               ', 'cyan')
            + f' {self.subevent}'
        )


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Periodic_Advertising_Create_Sync_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.67 LE Periodic Advertising Create Sync command
    '''

    class Options(SpecableFlag):
        USE_PERIODIC_ADVERTISER_LIST = 1 << 0
        REPORTING_INITIALLY_DISABLED = 1 << 1
        DUPLICATE_FILTERING_INITIALLY_ENABLED = 1 << 2

    class CteType(SpecableFlag):
        DO_NOT_SYNC_TO_PACKETS_WITH_AN_AOA_CONSTANT_TONE_EXTENSION = 1 << 0
        DO_NOT_SYNC_TO_PACKETS_WITH_AN_AOD_CONSTANT_TONE_EXTENSION_1US = 1 << 1
        DO_NOT_SYNC_TO_PACKETS_WITH_AN_AOD_CONSTANT_TONE_EXTENSION_2US = 1 << 2
        DO_NOT_SYNC_TO_PACKETS_WITH_A_TYPE_3_CONSTANT_TONE_EXTENSION = 1 << 3
        DO_NOT_SYNC_TO_PACKETS_WITHOUT_A_CONSTANT_TONE_EXTENSION = 1 << 4

    options: int = field(metadata=Options.type_metadata(1))
    advertising_sid: int = field(metadata=metadata(1))
    advertiser_address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    advertiser_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    skip: int = field(metadata=metadata(2))
    sync_timeout: int = field(metadata=metadata(2))
    sync_cte_type: int = field(metadata=CteType.type_metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Periodic_Advertising_Create_Sync_Cancel_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.68 LE Periodic Advertising Create Sync Cancel Command
    '''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Periodic_Advertising_Terminate_Sync_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.69 LE Periodic Advertising Terminate Sync Command
    '''

    sync_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Add_Device_To_Periodic_Advertiser_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''See Bluetooth spec @ 7.8.70 LE Add Device To Periodic Advertiser List.'''

    advertiser_address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    advertiser_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    advertising_sid: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remove_Device_From_Periodic_Advertiser_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''See Bluetooth spec @ 7.8.71 LE Remove Device From Periodic Advertiser List.'''

    advertiser_address_type: int = field(metadata=metadata(Address.ADDRESS_TYPE_SPEC))
    advertiser_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    advertising_sid: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Clear_Periodic_Advertiser_List_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''See Bluetooth spec @ 7.8.72 LE Clear Periodic Advertiser List.'''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Periodic_Advertiser_List_Size_ReturnParameters(
    HCI_StatusReturnParameters
):
    periodic_advertiser_list_size: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Read_Periodic_Advertiser_List_Size_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Read_Periodic_Advertiser_List_Size_Command(
    HCI_SyncCommand[HCI_LE_Read_Periodic_Advertiser_List_Size_ReturnParameters]
):
    '''See Bluetooth spec @ 7.8.73 LE Read Periodic Advertiser List Size.'''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Transmit_Power_ReturnParameters(HCI_StatusReturnParameters):
    min_tx_power: int = field(metadata=metadata(1))
    max_tx_power: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_Read_Transmit_Power_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_Transmit_Power_Command(
    HCI_SyncCommand[HCI_LE_Read_Transmit_Power_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.74 LE Read Transmit Power command
    '''


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_RF_Path_Compensation_ReturnParameters(HCI_StatusReturnParameters):
    rf_tx_path_compensation_value: int = field(metadata=metadata(-2))
    rf_rx_path_compensation_value: int = field(metadata=metadata(-2))


@HCI_SyncCommand.sync_command(HCI_LE_Read_RF_Path_Compensation_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_RF_Path_Compensation_Command(
    HCI_SyncCommand[HCI_LE_Read_RF_Path_Compensation_ReturnParameters]
):
    '''See Bluetooth spec @ 7.8.75 LE Read RF Path Compensation command.'''


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Write_RF_Path_Compensation_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''See Bluetooth spec @ 7.8.76 LE Write RF Path Compensation command.'''

    rf_tx_path_compensation_value: int = field(metadata=metadata(-2))
    rf_rx_path_compensation_value: int = field(metadata=metadata(-2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Privacy_Mode_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.77 LE Set Privacy Mode Command
    '''

    PrivacyMode = _PrivacyMode

    peer_identity_address_type: int = field(
        metadata=metadata(Address.ADDRESS_TYPE_SPEC)
    )
    peer_identity_address: Address = field(
        metadata=metadata(Address.parse_address_preceded_by_type)
    )
    privacy_mode: int = field(metadata=PrivacyMode.type_metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Receive_Enable_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.88 LE Set Periodic Advertising Receive Enable Command
    '''

    sync_handle: int = field(metadata=metadata(2))
    enable: int = field(metadata=metadata(1))

    class Enable(SpecableFlag):
        REPORTING_ENABLED = 1 << 0
        DUPLICATE_FILTERING_ENABLED = 1 << 1


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Periodic_Advertising_Sync_Transfer_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.89 LE Periodic Advertising Sync Transfer Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    service_data: int = field(metadata=metadata(2))
    sync_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Periodic_Advertising_Set_Info_Transfer_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.90 LE Periodic Advertising Set Info Transfer Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    service_data: int = field(metadata=metadata(2))
    advertising_handle: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Sync_Transfer_Parameters_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.91 LE Set Periodic Advertising Sync Transfer Parameters
    command
    '''

    connection_handle: int = field(metadata=metadata(2))
    mode: int = field(metadata=metadata(1))
    skip: int = field(metadata=metadata(2))
    sync_timeout: int = field(metadata=metadata(2))
    cte_type: int = field(metadata=CteType.type_metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Default_Periodic_Advertising_Sync_Transfer_Parameters_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.92 LE Set Default Periodic Advertising Sync Transfer
    Parameters command
    '''

    mode: int = field(metadata=metadata(1))
    skip: int = field(metadata=metadata(2))
    sync_timeout: int = field(metadata=metadata(2))
    cte_type: int = field(metadata=CteType.type_metadata(1))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Subevent_Data_ReturnParameters(
    HCI_StatusReturnParameters
):
    advertising_handle: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Set_Periodic_Advertising_Subevent_Data_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Subevent_Data_Command(
    HCI_SyncCommand[HCI_LE_Set_Periodic_Advertising_Subevent_Data_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.125 LE Set Periodic Advertising Subevent Data command

    Parameters cut short, for example by a Subevent_Data_Length larger than the
    data that follows, decode with ``complete`` false so the Controller can
    still return a status.
    '''

    advertising_handle: int = field(metadata=metadata(1))
    subevent: Sequence[int] = field(metadata=metadata(1, list_begin=True))
    response_slot_start: Sequence[int] = field(metadata=metadata(1))
    response_slot_count: Sequence[int] = field(metadata=metadata(1))
    subevent_data: Sequence[bytes] = field(metadata=metadata('v', list_end=True))
    complete: bool = field(default=True, compare=False)

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        subevents: list[int] = []
        starts: list[int] = []
        counts: list[int] = []
        data: list[bytes] = []
        complete = len(parameters) >= 2
        offset = 2
        for _ in range(parameters[1] if complete else 0):
            if offset + 4 > len(parameters):
                complete = False
                break
            subevent, start, slots, length = parameters[offset : offset + 4]
            value = parameters[offset + 4 : offset + 4 + length]
            offset += 4 + length
            subevents.append(subevent)
            starts.append(start)
            counts.append(slots)
            data.append(value)
            if len(value) < length:
                complete = False
                break
        command = cls(
            parameters[0] if parameters else 0,
            subevents,
            starts,
            counts,
            data,
            complete=complete and offset == len(parameters),
        )
        command.parameters = parameters
        return command


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Response_Data_ReturnParameters(
    HCI_StatusReturnParameters
):
    sync_handle: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(
    HCI_LE_Set_Periodic_Advertising_Response_Data_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Advertising_Response_Data_Command(
    HCI_SyncCommand[HCI_LE_Set_Periodic_Advertising_Response_Data_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.126 LE Set Periodic Advertising Response Data command

    As for subevent data, parameters cut short decode with ``complete`` false.
    '''

    sync_handle: int = field(metadata=metadata(2))
    request_event: int = field(metadata=metadata(2))
    request_subevent: int = field(metadata=metadata(1))
    response_subevent: int = field(metadata=metadata(1))
    response_slot: int = field(metadata=metadata(1))
    response_data: bytes = field(metadata=metadata('v'))
    complete: bool = field(default=True, compare=False)

    # Sync_Handle through Response_Data_Length.
    FIXED_SIZE: ClassVar[int] = 8

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        fixed = parameters[: cls.FIXED_SIZE].ljust(cls.FIXED_SIZE, b'\0')
        handle, event, request, response, slot, length = struct.unpack('<HHBBBB', fixed)
        data = parameters[cls.FIXED_SIZE : cls.FIXED_SIZE + length]
        command = cls(
            handle,
            event,
            request,
            response,
            slot,
            data,
            complete=len(parameters) == cls.FIXED_SIZE + length,
        )
        command.parameters = parameters
        return command


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Sync_Subevent_ReturnParameters(HCI_StatusReturnParameters):
    sync_handle: int = field(metadata=metadata(2))


@HCI_SyncCommand.sync_command(HCI_LE_Set_Periodic_Sync_Subevent_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Periodic_Sync_Subevent_Command(
    HCI_SyncCommand[HCI_LE_Set_Periodic_Sync_Subevent_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.127 LE Set Periodic Sync Subevent command

    Num_Subevents_To_Sync above the subevents present decodes with ``complete``
    false.
    '''

    sync_handle: int = field(metadata=metadata(2))
    periodic_advertising_properties: int = field(metadata=metadata(2))
    subevent: Sequence[int] = field(
        metadata=metadata(1, list_begin=True, list_end=True)
    )
    complete: bool = field(default=True, compare=False)

    # Sync_Handle, Periodic_Advertising_Properties and Num_Subevents_To_Sync.
    FIXED_SIZE: ClassVar[int] = 5

    @classmethod
    def from_parameters(cls, parameters: bytes) -> Self:
        fixed = parameters[: cls.FIXED_SIZE].ljust(cls.FIXED_SIZE, b'\0')
        handle, properties, count = struct.unpack('<HHB', fixed)
        subevents = parameters[cls.FIXED_SIZE : cls.FIXED_SIZE + count]
        command = cls(
            handle,
            properties,
            list(subevents),
            complete=len(parameters) == cls.FIXED_SIZE + count,
        )
        command.parameters = parameters
        return command


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_ISO_TX_Sync_ReturnParameters(
    HCI_StatusAndConnectionHandleReturnParameters
):
    packet_sequence_number: int = field(metadata=metadata(2))
    tx_time_stamp: int = field(metadata=metadata(4))
    time_offset: int = field(metadata=metadata(3))


@HCI_SyncCommand.sync_command(HCI_LE_Read_ISO_TX_Sync_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_ISO_TX_Sync_Command(
    HCI_SyncCommand[HCI_LE_Read_ISO_TX_Sync_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.96 LE Read ISO TX Sync command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Set_CIG_Parameters_ReturnParameters(HCI_StatusReturnParameters):
    cig_id: int = field(metadata=metadata(1))
    connection_handle: Sequence[int] = field(
        metadata=metadata(2, list_begin=True, list_end=True)
    )


@HCI_SyncCommand.sync_command(HCI_LE_Set_CIG_Parameters_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_CIG_Parameters_Command(
    HCI_SyncCommand[HCI_LE_Set_CIG_Parameters_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.97 LE Set CIG Parameters Command
    '''

    cig_id: int = field(metadata=metadata(1))
    sdu_interval_c_to_p: int = field(metadata=metadata(3))
    sdu_interval_p_to_c: int = field(metadata=metadata(3))
    worst_case_sca: int = field(metadata=metadata(1))
    packing: int = field(metadata=metadata(1))
    framing: int = field(metadata=metadata(1))
    max_transport_latency_c_to_p: int = field(metadata=metadata(2))
    max_transport_latency_p_to_c: int = field(metadata=metadata(2))
    cis_id: Sequence[int] = field(metadata=metadata(1, list_begin=True))
    max_sdu_c_to_p: Sequence[int] = field(metadata=metadata(2))
    max_sdu_p_to_c: Sequence[int] = field(metadata=metadata(2))
    phy_c_to_p: Sequence[int] = field(metadata=metadata(1))
    phy_p_to_c: Sequence[int] = field(metadata=metadata(1))
    rtn_c_to_p: Sequence[int] = field(metadata=metadata(1))
    rtn_p_to_c: Sequence[int] = field(metadata=metadata(1, list_end=True))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_LE_Set_CIG_Parameters_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_CIG_Parameters_Test_Command(
    HCI_SyncCommand[HCI_LE_Set_CIG_Parameters_ReturnParameters]
):
    """Core Vol 4, Part E, 7.8.98: LE Set CIG Parameters Test."""

    cig_id: int = field(metadata=metadata(1))
    sdu_interval_c_to_p: int = field(metadata=metadata(3))
    sdu_interval_p_to_c: int = field(metadata=metadata(3))
    ft_c_to_p: int = field(metadata=metadata(1))
    ft_p_to_c: int = field(metadata=metadata(1))
    iso_interval: int = field(metadata=metadata(2))
    worst_case_sca: int = field(metadata=metadata(1))
    packing: int = field(metadata=metadata(1))
    framing: int = field(metadata=metadata(1))
    cis_id: Sequence[int] = field(metadata=metadata(1, list_begin=True))
    nse: Sequence[int] = field(metadata=metadata(1))
    max_sdu_c_to_p: Sequence[int] = field(metadata=metadata(2))
    max_sdu_p_to_c: Sequence[int] = field(metadata=metadata(2))
    max_pdu_c_to_p: Sequence[int] = field(metadata=metadata(2))
    max_pdu_p_to_c: Sequence[int] = field(metadata=metadata(2))
    phy_c_to_p: Sequence[int] = field(metadata=metadata(1))
    phy_p_to_c: Sequence[int] = field(metadata=metadata(1))
    bn_c_to_p: Sequence[int] = field(metadata=metadata(1))
    bn_p_to_c: Sequence[int] = field(metadata=metadata(1, list_end=True))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Create_CIS_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.99 LE Create CIS command
    '''

    cis_connection_handle: Sequence[int] = field(metadata=metadata(2, list_begin=True))
    acl_connection_handle: Sequence[int] = field(metadata=metadata(2, list_end=True))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Remove_CIG_ReturnParameters(HCI_StatusReturnParameters):
    cig_id: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_Remove_CIG_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remove_CIG_Command(HCI_SyncCommand[HCI_LE_Remove_CIG_ReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.100 LE Remove CIG command
    '''

    cig_id: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Accept_CIS_Request_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.101 LE Accept CIS Request command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Reject_CIS_Request_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.102 LE Reject CIS Request command
    '''

    connection_handle: int = field(metadata=metadata(2))
    reason: int = field(metadata=metadata(STATUS_SPEC))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Create_BIG_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.103 LE Create BIG command
    '''

    big_handle: int = field(metadata=metadata(1))
    advertising_handle: int = field(metadata=metadata(1))
    num_bis: int = field(metadata=metadata(1))
    sdu_interval: int = field(metadata=metadata(3))
    max_sdu: int = field(metadata=metadata(2))
    max_transport_latency: int = field(metadata=metadata(2))
    rtn: int = field(metadata=metadata(1))
    phy: int = field(metadata=metadata(1))
    packing: int = field(metadata=metadata(1))
    framing: int = field(metadata=metadata(1))
    encryption: int = field(metadata=metadata(1))
    broadcast_code: bytes = field(metadata=metadata(16))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Create_BIG_Test_Command(HCI_AsyncCommand):
    '''See Bluetooth spec @ 7.8.104 LE Create BIG Test command.'''

    big_handle: int = field(metadata=metadata(1))
    advertising_handle: int = field(metadata=metadata(1))
    num_bis: int = field(metadata=metadata(1))
    sdu_interval: int = field(metadata=metadata(3))
    iso_interval: int = field(metadata=metadata(2))
    nse: int = field(metadata=metadata(1))
    max_sdu: int = field(metadata=metadata(2))
    max_pdu: int = field(metadata=metadata(2))
    phy: int = field(metadata=metadata(1))
    packing: int = field(metadata=metadata(1))
    framing: int = field(metadata=metadata(1))
    bn: int = field(metadata=metadata(1))
    irc: int = field(metadata=metadata(1))
    pto: int = field(metadata=metadata(1))
    encryption: int = field(metadata=metadata(1))
    broadcast_code: bytes = field(metadata=metadata(16))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Terminate_BIG_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.105 LE Terminate BIG command
    '''

    big_handle: int = field(metadata=metadata(1))
    reason: int = field(metadata=metadata(STATUS_SPEC))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_BIG_Create_Sync_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.106 LE BIG Create Sync command
    '''

    big_handle: int = field(metadata=metadata(1))
    sync_handle: int = field(metadata=metadata(2))
    encryption: int = field(metadata=metadata(1))
    broadcast_code: bytes = field(metadata=metadata(16))
    mse: int = field(metadata=metadata(1))
    big_sync_timeout: int = field(metadata=metadata(2))
    bis: Sequence[int] = field(metadata=metadata(1, list_begin=True, list_end=True))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_BIG_Terminate_Sync_ReturnParameters(HCI_StatusReturnParameters):
    big_handle: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(HCI_LE_BIG_Terminate_Sync_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_BIG_Terminate_Sync_Command(
    HCI_SyncCommand[HCI_LE_BIG_Terminate_Sync_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.107. LE BIG Terminate Sync command
    '''

    big_handle: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Setup_ISO_Data_Path_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.109 LE Setup ISO Data Path command
    '''

    class Direction(SpecableEnum):
        HOST_TO_CONTROLLER = 0x00
        CONTROLLER_TO_HOST = 0x01

    connection_handle: int = field(metadata=metadata(2))
    data_path_direction: int = field(metadata=Direction.type_metadata(1))
    data_path_id: int = field(metadata=metadata(1))
    codec_id: CodingFormat = field(metadata=metadata(CodingFormat.parse_from_bytes))
    controller_delay: int = field(metadata=metadata(3))
    codec_configuration: bytes = field(metadata=metadata("v"))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Remove_ISO_Data_Path_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.110 LE Remove ISO Data Path command
    '''

    connection_handle: int = field(metadata=metadata(2))
    data_path_direction: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_ISO_Transmit_Test_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''See Bluetooth spec @ 7.8.111 LE ISO Transmit Test command.'''

    connection_handle: int = field(metadata=metadata(2))
    payload_type: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_ISO_Receive_Test_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''See Bluetooth spec @ 7.8.112 LE ISO Receive Test command.'''

    connection_handle: int = field(metadata=metadata(2))
    payload_type: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_ISO_Read_Test_Counters_ReturnParameters(
    HCI_StatusAndConnectionHandleReturnParameters
):
    received_sdu_count: int = field(metadata=metadata(4))
    missed_sdu_count: int = field(metadata=metadata(4))
    failed_sdu_count: int = field(metadata=metadata(4))


@HCI_SyncCommand.sync_command(HCI_LE_ISO_Read_Test_Counters_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_ISO_Read_Test_Counters_Command(
    HCI_SyncCommand[HCI_LE_ISO_Read_Test_Counters_ReturnParameters]
):
    '''See Bluetooth spec @ 7.8.113 LE ISO Read Test Counters command.'''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_LE_ISO_Read_Test_Counters_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_ISO_Test_End_Command(
    HCI_SyncCommand[HCI_LE_ISO_Read_Test_Counters_ReturnParameters]
):
    '''See Bluetooth spec @ 7.8.114 LE ISO Test End command.'''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Host_Feature_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.115 LE Set Host Feature Command
    '''

    bit_number: int = field(metadata=metadata(1))
    bit_value: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Host_Feature_V2_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    """Set a Host feature by its 16-bit index (Core Vol 4, Part E, 7.8.115)."""

    bit_number: int = field(metadata=metadata(2))
    bit_value: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_ISO_Link_Quality_ReturnParameters(
    HCI_StatusAndConnectionHandleReturnParameters
):
    tx_unacked_packets: int = field(metadata=metadata(4))
    tx_flushed_packets: int = field(metadata=metadata(4))
    tx_last_subevent_packets: int = field(metadata=metadata(4))
    retransmitted_packets: int = field(metadata=metadata(4))
    crc_error_packets: int = field(metadata=metadata(4))
    rx_unreceived_packets: int = field(metadata=metadata(4))
    duplicate_packets: int = field(metadata=metadata(4))


@HCI_SyncCommand.sync_command(HCI_LE_Read_ISO_Link_Quality_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_ISO_Link_Quality_Command(
    HCI_SyncCommand[HCI_LE_Read_ISO_Link_Quality_ReturnParameters]
):
    """Core Vol 4, Part E, 7.8.116: LE Read ISO Link Quality."""

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Enhanced_Read_Transmit_Power_Level_ReturnParameters(
    HCI_StatusAndConnectionHandleReturnParameters
):
    phy: int = field(metadata=metadata(1))
    current_tx_power_level: int = field(metadata=metadata(-1))
    max_tx_power_level: int = field(metadata=metadata(-1))


@HCI_SyncCommand.sync_command(
    HCI_LE_Enhanced_Read_Transmit_Power_Level_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Enhanced_Read_Transmit_Power_Level_Command(
    HCI_SyncCommand[HCI_LE_Enhanced_Read_Transmit_Power_Level_ReturnParameters]
):
    '''See Bluetooth spec @ 7.8.117 LE Enhanced Read Transmit Power Level command.'''

    connection_handle: int = field(metadata=metadata(2))
    phy: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Read_Remote_Transmit_Power_Level_Command(HCI_AsyncCommand):
    '''See Bluetooth spec @ 7.8.118 LE Read Remote Transmit Power Level command.'''

    connection_handle: int = field(metadata=metadata(2))
    phy: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Path_Loss_Reporting_Parameters_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''See Bluetooth spec @ 7.8.119 LE Set Path Loss Reporting Parameters command.'''

    connection_handle: int = field(metadata=metadata(2))
    high_threshold: int = field(metadata=metadata(1))
    high_hysteresis: int = field(metadata=metadata(1))
    low_threshold: int = field(metadata=metadata(1))
    low_hysteresis: int = field(metadata=metadata(1))
    min_time_spent: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Path_Loss_Reporting_Enable_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''See Bluetooth spec @ 7.8.120 LE Set Path Loss Reporting Enable command.'''

    connection_handle: int = field(metadata=metadata(2))
    enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Transmit_Power_Reporting_Enable_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''See Bluetooth spec @ 7.8.121 LE Set Transmit Power Reporting Enable command.'''

    connection_handle: int = field(metadata=metadata(2))
    local_enable: int = field(metadata=metadata(1))
    remote_enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Default_Subrate_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.123 LE Set Default Subrate command
    '''

    subrate_min: int = field(metadata=metadata(2))
    subrate_max: int = field(metadata=metadata(2))
    max_latency: int = field(metadata=metadata(2))
    continuation_number: int = field(metadata=metadata(2))
    supervision_timeout: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Subrate_Request_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.124 LE Subrate Request command
    '''

    connection_handle: int = field(metadata=metadata(2))
    subrate_min: int = field(metadata=metadata(2))
    subrate_max: int = field(metadata=metadata(2))
    max_latency: int = field(metadata=metadata(2))
    continuation_number: int = field(metadata=metadata(2))
    supervision_timeout: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_All_Local_Supported_Features_ReturnParameters(
    HCI_StatusReturnParameters
):
    max_page: int = field(metadata=metadata(1))
    le_features: bytes = field(metadata=metadata(248))


@HCI_SyncCommand.sync_command(HCI_LE_Read_All_Local_Supported_Features_ReturnParameters)
class HCI_LE_Read_All_Local_Supported_Features_Command(
    HCI_SyncCommand[HCI_LE_Read_All_Local_Supported_Features_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.128 LE Read All Local Supported Features Command
    '''


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Read_All_Remote_Features_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.129 LE Read All Remote Features Command
    '''

    connection_handle: int = field(metadata=metadata(2))
    pages_requested: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_CS_Read_Local_Supported_Capabilities_ReturnParameters(
    HCI_StatusReturnParameters
):
    num_config_supported: int = field(metadata=metadata(1))
    max_consecutive_procedures_supported: int = field(metadata=metadata(2))
    num_antennas_supported: int = field(metadata=metadata(1))
    max_antenna_paths_supported: int = field(metadata=metadata(1))
    roles_supported: int = field(metadata=metadata(1))
    modes_supported: int = field(metadata=metadata(1))
    rtt_capability: int = field(metadata=metadata(1))
    rtt_aa_only_n: int = field(metadata=metadata(1))
    rtt_sounding_n: int = field(metadata=metadata(1))
    rtt_random_sequence_n: int = field(metadata=metadata(1))
    nadm_sounding_capability: int = field(metadata=metadata(2))
    nadm_random_capability: int = field(metadata=metadata(2))
    cs_sync_phys_supported: int = field(metadata=metadata(CS_SYNC_PHY_SUPPORTED_SPEC))
    subfeatures_supported: int = field(metadata=metadata(2))
    t_ip1_times_supported: int = field(metadata=metadata(2))
    t_ip2_times_supported: int = field(metadata=metadata(2))
    t_fcs_times_supported: int = field(metadata=metadata(2))
    t_pm_times_supported: int = field(metadata=metadata(2))
    t_sw_time_supported: int = field(metadata=metadata(1))
    tx_snr_capability: int = field(metadata=metadata(CS_SNR_SPEC))


@HCI_SyncCommand.sync_command(
    HCI_LE_CS_Read_Local_Supported_Capabilities_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_CS_Read_Local_Supported_Capabilities_Command(
    HCI_SyncCommand[HCI_LE_CS_Read_Local_Supported_Capabilities_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.130 LE CS Read Local Supported Capabilities command
    '''


# -----------------------------------------------------------------------------
# Bluetooth 6.3 LE Extended Feature Set — CS Enhancements (V2 variant).
# Adds the Inline PCT (IPT) timings and the 2M RTT sequence lengths after
# tx_snr_capability. Opcode 0x20A5. See Bluetooth spec @ 7.8.130 for the
# parameter list.
# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_CS_Read_Local_Supported_Capabilities_V2_ReturnParameters(
    HCI_StatusReturnParameters
):
    num_config_supported: int = field(metadata=metadata(1))
    max_consecutive_procedures_supported: int = field(metadata=metadata(2))
    num_antennas_supported: int = field(metadata=metadata(1))
    max_antenna_paths_supported: int = field(metadata=metadata(1))
    roles_supported: int = field(metadata=metadata(1))
    modes_supported: int = field(metadata=metadata(1))
    rtt_capability: int = field(metadata=metadata(1))
    rtt_aa_only_n: int = field(metadata=metadata(1))
    rtt_sounding_n: int = field(metadata=metadata(1))
    rtt_random_sequence_n: int = field(metadata=metadata(1))
    nadm_sounding_capability: int = field(metadata=metadata(2))
    nadm_random_capability: int = field(metadata=metadata(2))
    cs_sync_phys_supported: int = field(metadata=metadata(CS_SYNC_PHY_SUPPORTED_SPEC))
    subfeatures_supported: int = field(metadata=metadata(2))
    t_ip1_times_supported: int = field(metadata=metadata(2))
    t_ip2_times_supported: int = field(metadata=metadata(2))
    t_fcs_times_supported: int = field(metadata=metadata(2))
    t_pm_times_supported: int = field(metadata=metadata(2))
    t_sw_time_supported: int = field(metadata=metadata(1))
    tx_snr_capability: int = field(metadata=metadata(CS_SNR_SPEC))
    # V2 tail.
    t_ip2_ipt_times_supported: int = field(metadata=metadata(2))
    t_sw_ipt_times_supported: int = field(metadata=metadata(1))
    rtt_2m_aa_only_n: int = field(metadata=metadata(1))
    rtt_2m_sounding_n: int = field(metadata=metadata(1))
    rtt_2m_random_sequence_n: int = field(metadata=metadata(1))


@HCI_SyncCommand.sync_command(
    HCI_LE_CS_Read_Local_Supported_Capabilities_V2_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_CS_Read_Local_Supported_Capabilities_V2_Command(
    HCI_SyncCommand[HCI_LE_CS_Read_Local_Supported_Capabilities_V2_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.130 LE CS Read Local Supported Capabilities
    command [v2] (opcode 0x20A5). Introduced with LE Extended Feature Set /
    CS Enhancements to report Inline PCT (IPT) timing capabilities.
    '''


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_CS_Read_Remote_Supported_Capabilities_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.131 LE CS Read Remote Supported Capabilities command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_CS_Write_Cached_Remote_Supported_Capabilities_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.132 LE CS Write Cached Remote Supported Capabilities
    command
    '''

    connection_handle: int = field(metadata=metadata(2))
    num_config_supported: int = field(metadata=metadata(1))
    max_consecutive_procedures_supported: int = field(metadata=metadata(2))
    num_antennas_supported: int = field(metadata=metadata(1))
    max_antenna_paths_supported: int = field(metadata=metadata(1))
    roles_supported: int = field(metadata=metadata(1))
    modes_supported: int = field(metadata=metadata(1))
    rtt_capability: int = field(metadata=metadata(1))
    rtt_aa_only_n: int = field(metadata=metadata(1))
    rtt_sounding_n: int = field(metadata=metadata(1))
    rtt_random_sequence_n: int = field(metadata=metadata(1))
    nadm_sounding_capability: int = field(metadata=metadata(2))
    nadm_random_capability: int = field(metadata=metadata(2))
    cs_sync_phys_supported: int = field(metadata=metadata(CS_SYNC_PHY_SUPPORTED_SPEC))
    subfeatures_supported: int = field(metadata=metadata(2))
    t_ip1_times_supported: int = field(metadata=metadata(2))
    t_ip2_times_supported: int = field(metadata=metadata(2))
    t_fcs_times_supported: int = field(metadata=metadata(2))
    t_pm_times_supported: int = field(metadata=metadata(2))
    t_sw_time_supported: int = field(metadata=metadata(1))
    tx_snr_capability: int = field(metadata=metadata(CS_SNR_SPEC))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_CS_Security_Enable_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.133 LE CS Security Enable command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_CS_Set_Default_Settings_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.134 LE CS Security Enable command
    '''

    connection_handle: int = field(metadata=metadata(2))
    role_enable: int = field(metadata=metadata(CS_ROLE_MASK_SPEC))
    cs_sync_antenna_selection: int = field(metadata=metadata(1))
    max_tx_power: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_CS_Read_Remote_FAE_Table_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.135 LE CS Read Remote FAE Table command
    '''

    connection_handle: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_CS_Write_Cached_Remote_FAE_Table_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.136  LE CS Write Cached Remote FAE Table command
    '''

    connection_handle: int = field(metadata=metadata(2))
    remote_fae_table: bytes = field(metadata=metadata(72))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_CS_Create_Config_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.137 LE CS Create Config command
    '''

    class ChannelSelectionType(SpecableEnum):
        ALGO_3B = 0
        ALGO_3C = 1

    class Ch3cShape(SpecableEnum):
        HAT = 0x00
        X = 0x01

    connection_handle: int = field(metadata=metadata(2))
    config_id: int = field(metadata=metadata(1))
    create_context: int = field(metadata=metadata(1))
    main_mode_type: int = field(metadata=metadata(1))
    sub_mode_type: int = field(metadata=metadata(1))
    min_main_mode_steps: int = field(metadata=metadata(1))
    max_main_mode_steps: int = field(metadata=metadata(1))
    main_mode_repetition: int = field(metadata=metadata(1))
    mode_0_steps: int = field(metadata=metadata(1))
    role: int = field(metadata=metadata(CS_ROLE_SPEC))
    rtt_type: int = field(metadata=metadata(RTT_TYPE_SPEC))
    cs_sync_phy: int = field(metadata=metadata(CS_SYNC_PHY_SPEC))
    channel_map: bytes = field(metadata=metadata(10))
    channel_map_repetition: int = field(metadata=metadata(1))
    channel_selection_type: int = field(metadata=ChannelSelectionType.type_metadata(1))
    ch3c_shape: int = field(metadata=Ch3cShape.type_metadata(1))
    ch3c_jump: int = field(metadata=metadata(1))
    # Bluetooth 6.3 CS Enhancements: the last byte was reserved before 6.3.
    # Bit 0 enables Inline PCT in the CS reflector; zero keeps 6.0 behavior.
    cs_enhancements: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_CS_Remove_Config_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.138 LE CS Remove Config command
    '''

    connection_handle: int = field(metadata=metadata(2))
    config_id: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_CS_Set_Channel_Classification_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.139 LE CS Set Channel Classification command
    '''

    channel_classification: bytes = field(metadata=metadata(10))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusAndConnectionHandleReturnParameters)
@dataclasses.dataclass
class HCI_LE_CS_Set_Procedure_Parameters_Command(
    HCI_SyncCommand[HCI_StatusAndConnectionHandleReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.140 LE CS Set Procedure Parameters command
    '''

    connection_handle: int = field(metadata=metadata(2))
    config_id: int = field(metadata=metadata(1))
    max_procedure_len: int = field(metadata=metadata(2))
    min_procedure_interval: int = field(metadata=metadata(2))
    max_procedure_interval: int = field(metadata=metadata(2))
    max_procedure_count: int = field(metadata=metadata(2))
    min_subevent_len: int = field(metadata=metadata(3))
    max_subevent_len: int = field(metadata=metadata(3))
    tone_antenna_config_selection: int = field(metadata=metadata(1))
    phy: int = field(metadata=metadata(1))
    tx_power_delta: int = field(metadata=metadata(1))
    preferred_peer_antenna: int = field(metadata=metadata(1))
    snr_control_initiator: int = field(metadata=metadata(CS_SNR_SPEC))
    snr_control_reflector: int = field(metadata=metadata(CS_SNR_SPEC))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_CS_Procedure_Enable_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.141 LE CS Procedure Enable command
    '''

    connection_handle: int = field(metadata=metadata(2))
    config_id: int = field(metadata=metadata(1))
    enable: int = field(metadata=metadata(1))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_CS_Test_Command(HCI_SyncCommand[HCI_StatusReturnParameters]):
    '''
    See Bluetooth spec @ 7.8.142 LE CS Test command
    '''

    main_mode_type: int = field(metadata=metadata(1))
    sub_mode_type: int = field(metadata=metadata(1))
    main_mode_repetition: int = field(metadata=metadata(1))
    mode_0_steps: int = field(metadata=metadata(1))
    role: int = field(metadata=metadata(CS_ROLE_SPEC))
    rtt_type: int = field(metadata=metadata(RTT_TYPE_SPEC))
    cs_sync_phy: int = field(metadata=metadata(CS_SYNC_PHY_SPEC))
    cs_sync_antenna_selection: int = field(metadata=metadata(1))
    subevent_len: int = field(metadata=metadata(3))
    subevent_interval: int = field(metadata=metadata(2))
    max_num_subevents: int = field(metadata=metadata(1))
    transmit_power_level: int = field(metadata=metadata(1))
    t_ip1_time: int = field(metadata=metadata(1))
    t_ip2_time: int = field(metadata=metadata(1))
    t_fcs_time: int = field(metadata=metadata(1))
    t_pm_time: int = field(metadata=metadata(1))
    t_sw_time: int = field(metadata=metadata(1))
    tone_antenna_config_selection: int = field(metadata=metadata(1))
    reserved: int = field(metadata=metadata(1))
    snr_control_initiator: int = field(metadata=metadata(CS_SNR_SPEC))
    snr_control_reflector: int = field(metadata=metadata(CS_SNR_SPEC))
    drbg_nonce: int = field(metadata=metadata(2))
    channel_map_repetition: int = field(metadata=metadata(1))
    override_config: int = field(metadata=metadata(2))
    override_parameters_data: bytes = field(metadata=metadata("v"))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_CS_Test_End_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.143 LE CS Test End command
    '''


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Frame_Space_Update_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.151 LE Frame Space Update command
    '''

    class SpacingType(SpecableFlag):
        T_IFS_ACL_CP = 1 << 0
        T_IFS_ACL_PC = 1 << 1
        T_MCES = 1 << 2
        T_IFS_CIS = 1 << 3
        T_MSS_CIS = 1 << 4

    connection_handle: int = field(metadata=metadata(2))
    frame_space_min: int = field(metadata=metadata(2))
    frame_space_max: int = field(metadata=metadata(2))
    phys: int = field(metadata=PhyBit.type_metadata(1))
    spacing_types: int = field(metadata=SpacingType.type_metadata(2))


# -----------------------------------------------------------------------------
@HCI_Command.command
@dataclasses.dataclass
class HCI_LE_Connection_Rate_Request_Command(HCI_AsyncCommand):
    '''
    See Bluetooth spec @ 7.8.154 LE Connection Rate Request command
    '''

    connection_handle: int = field(metadata=metadata(2))
    connection_interval_min: int = field(metadata=metadata(2))
    connection_interval_max: int = field(metadata=metadata(2))
    subrate_min: int = field(metadata=metadata(2))
    subrate_max: int = field(metadata=metadata(2))
    max_latency: int = field(metadata=metadata(2))
    continuation_number: int = field(metadata=metadata(2))
    supervision_timeout: int = field(metadata=metadata(2))
    min_ce_length: int = field(metadata=metadata(2))
    max_ce_length: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@HCI_SyncCommand.sync_command(HCI_StatusReturnParameters)
@dataclasses.dataclass
class HCI_LE_Set_Default_Rate_Parameters_Command(
    HCI_SyncCommand[HCI_StatusReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.155 LE Set Default Rate Parameters command
    '''

    connection_interval_min: int = field(metadata=metadata(2))
    connection_interval_max: int = field(metadata=metadata(2))
    subrate_min: int = field(metadata=metadata(2))
    subrate_max: int = field(metadata=metadata(2))
    max_latency: int = field(metadata=metadata(2))
    continuation_number: int = field(metadata=metadata(2))
    supervision_timeout: int = field(metadata=metadata(2))
    min_ce_length: int = field(metadata=metadata(2))
    max_ce_length: int = field(metadata=metadata(2))


# -----------------------------------------------------------------------------
@dataclasses.dataclass
class HCI_LE_Read_Minimum_Supported_Connection_Interval_ReturnParameters(
    HCI_StatusReturnParameters
):
    minimum_supported_connection_interval: int = field(metadata=metadata(1))
    group_min: Sequence[int] = field(metadata=metadata(2, list_begin=True))
    group_max: Sequence[int] = field(metadata=metadata(2))
    group_stride: Sequence[int] = field(metadata=metadata(2, list_end=True))


@HCI_SyncCommand.sync_command(
    HCI_LE_Read_Minimum_Supported_Connection_Interval_ReturnParameters
)
@dataclasses.dataclass
class HCI_LE_Read_Minimum_Supported_Connection_Interval_Command(
    HCI_SyncCommand[HCI_LE_Read_Minimum_Supported_Connection_Interval_ReturnParameters]
):
    '''
    See Bluetooth spec @ 7.8.156 LE Read Minimum Supported Connection Interval command
    '''
