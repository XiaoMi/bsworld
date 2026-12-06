# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""BIG event layout for a Host configuration (Core Vol 6, Part B, 4.4.6)."""

from __future__ import annotations

from dataclasses import replace
from math import ceil
from typing import TYPE_CHECKING

from bscontroller.linklayer import LL_IFS_US
from bscontroller.linklayer.bis import BigInfo, generate_big_seed
from bscontroller.linklayer.isoal import IsoalParameters
from bscontroller.radio.base import Phy

if TYPE_CHECKING:
    from collections.abc import Iterable
    from random import Random

    from bscontroller.linklayer.api import BigConfig


def isoal_parameters(info: BigInfo) -> IsoalParameters:
    return IsoalParameters(
        info.framed,
        info.bn,
        info.max_pdu,
        info.max_sdu,
        info.interval_us,
        info.sdu_interval_us,
    )


def big_parameters(
    config: BigConfig,
    *,
    random: Random,
    channel_map: int,
    used_access_addresses: set[int],
    seed_access_addresses: Iterable[int],
) -> BigInfo:
    """Choose a BIG's event layout for the Host configuration (Core Vol 6,
    Part B, 4.4.6; Vol 4, Part E, 7.8.103); explicit test parameters are used
    as given.

    Raises ValueError when no layout fits the ISO_Interval or the latency.
    """
    phy = Phy.LE_2M if config.phy & 2 else Phy.LE_1M if config.phy & 1 else Phy.LE_CODED
    framed = bool(config.framing)
    if config.test is not None:
        test = config.test
        interval, nse, bn, pto, irc, max_pdu = (
            test.iso_interval,
            test.nse,
            test.bn,
            test.pto,
            test.irc,
            test.max_pdu,
        )
    else:
        # Prefer the requested unframed geometry. When its integral timing
        # or burst capacity is unavailable, the Host allows framed PDUs.
        interval = max(4, min(3200, config.sdu_interval_us // 1250))
        if interval * 1250 != config.sdu_interval_us:
            framed = True
        budget = config.max_sdu + (7 if framed else 0)
        bn = max(1, ceil(budget / 249))
        if bn > 7:
            # Framed SDUs can span events; shorten the interval to provide
            # enough bursts per SDU interval without exceeding Max_PDU.
            interval = max(4, config.sdu_interval_us * 7 * 249 // (budget * 1250))
            bn, framed = 7, True
        max_pdu = (
            min(
                251,
                ceil(
                    (config.max_sdu + 7) * interval * 1250 / config.sdu_interval_us / bn
                )
                + 2,
            )
            if framed
            else ceil(config.max_sdu / bn)
        )
        irc = min(15, 31 // bn, config.rtn + 1)
        nse, pto = bn * irc, 0
    mpt = phy.airtime_us(2 + max_pdu + 4 * config.encryption)
    spacing = mpt + LL_IFS_US
    sub_interval = spacing * config.num_bis if config.packing else spacing
    bis_spacing = spacing if config.packing else spacing * nse
    seed = generate_big_seed(
        random, config.num_bis, used_access_addresses, seed_access_addresses
    )
    info = BigInfo(
        offset_us=990,
        iso_interval=interval,
        num_bis=config.num_bis,
        nse=nse,
        bn=bn,
        sub_interval_us=sub_interval,
        pto=pto,
        bis_spacing_us=bis_spacing,
        irc=irc,
        max_pdu=max_pdu,
        seed_access_address=seed,
        sdu_interval_us=config.sdu_interval_us,
        max_sdu=config.max_sdu,
        base_crc_init=random.getrandbits(16),
        channel_map=channel_map,
        phy=phy,
        framed=framed,
        giv=random.randbytes(8) if config.encryption else b'',
        gskd=random.randbytes(16) if config.encryption else b'',
    )
    isoal_parameters(info)
    if info.framed and (
        info.bn * (info.max_pdu - 2) * info.sdu_interval_us * 10000
        < (info.max_sdu + 5) * info.interval_us * 10001
    ):
        raise ValueError('framed data exceeds ISOAL bandwidth')
    # RTN is a recommendation (Vol 4, E, 7.8.103). Reduce repetitions when
    # their airtime cannot fit, rather than rejecting an otherwise viable
    # Coded or multi-BIS stream. Explicit test parameters are never altered.
    while (
        config.test is None
        and info.irc > 1
        and (
            info.duration_us + LL_IFS_US > info.interval_us
            or info.transport_latency_us > config.max_transport_latency_ms * 1000
        )
    ):
        irc = info.irc - 1
        info = replace(
            info,
            nse=bn * irc,
            irc=irc,
            bis_spacing_us=spacing if config.packing else spacing * bn * irc,
        )
    if info.duration_us + LL_IFS_US > info.interval_us:
        raise ValueError('BIG subevents exceed ISO_Interval')
    if info.transport_latency_us > 0xFFFFFF or (
        config.test is None
        and info.transport_latency_us > config.max_transport_latency_ms * 1000
    ):
        raise ValueError('BIG exceeds requested transport latency')
    return info
