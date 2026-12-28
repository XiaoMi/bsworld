# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""HCI packet codecs, command handling, and H4 framing.

Commands, events, and ACL and ISO data packets are classes in this module.
``bytes(packet)`` serializes a packet to H4, for example
``bytes(HCI_Reset_Command())`` gives ``01 03 0c 00``, and
``HCI_Packet.from_bytes(packet)`` parses one complete H4 packet. ``H4Parser``
splits a byte stream into packets. ``LeFeature`` names the LE feature bits
(Core Vol 6, Part B, 4.6) and ``LeFeatureMask`` is a set of them.
"""

from bscontroller.linklayer.features import LeFeature as LeFeature
from bscontroller.linklayer.features import LeFeatureMask as LeFeatureMask

from . import packets as _packets
from .packets import *  # noqa: F403
from .transport import H4Parser as H4Parser

__all__ = sorted(('H4Parser', 'LeFeature', 'LeFeatureMask', *_packets.__all__))
