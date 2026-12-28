# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Transfer periodic advertising syncs over a connection."""

import asyncio

import pytest
from tests.integration.uml.common import require_bumble
from tests.integration.uml.zephyr.shell import shell_identity

require_bumble()

from bumble import hci  # noqa: E402
from bumble.device import (  # noqa: E402
    AdvertisingEventProperties,
    AdvertisingParameters,
    PeriodicAdvertisingParameters,
    PeriodicAdvertisingSync,
)
from tests.integration.uml.zephyr.peer import (  # noqa: E402
    BUMBLE_ADDRESS,
    PERIODIC_ADVERTISER_ADDRESS,
    TIMEOUT,
    bumble_address,
    connect,
    disconnect,
)

_PERIODIC_DATA = bytes.fromhex("03ff4253")
_SERVICE_DATA = 0xB501
_ADVERTISER = f"P:{PERIODIC_ADVERTISER_ADDRESS}"


async def _connect_for_transfer(peer, shell_central):
    connection = await connect(peer, shell_central=shell_central)
    await peer.shell.wait_log(r"LE Features: 0x[0-9a-f]{16}")
    return connection


async def _configure_transfer_reception(device, connection) -> None:
    # Configure PAST reception with periodic reports and no skipped events.
    await device.send_sync_command(
        hci.HCI_LE_Set_Periodic_Advertising_Sync_Transfer_Parameters_Command(
            connection_handle=connection.handle,
            mode=2,
            skip=0,
            sync_timeout=200,
            cte_type=0,
        )
    )


async def _receive_transfer(channel, device, connection, address):
    """Report ``"listening"``, then check and return the transferred sync."""
    received = asyncio.get_running_loop().create_future()
    reports = asyncio.Queue()

    def on_transfer(sync, source):
        sync.on(
            PeriodicAdvertisingSync.EVENT_PERIODIC_ADVERTISEMENT, reports.put_nowait
        )
        received.set_result((sync, source))

    device.once(device.EVENT_PERIODIC_ADVERTISING_SYNC_TRANSFER, on_transfer)
    channel.send("listening")
    sync, source = await asyncio.wait_for(received, TIMEOUT)
    try:
        assert source is connection
        assert sync.state is PeriodicAdvertisingSync.State.ESTABLISHED
        assert sync.advertiser_address == bumble_address(address)
        report = await asyncio.wait_for(reports.get(), TIMEOUT)
        assert report.data_bytes == _PERIODIC_DATA
    except BaseException:
        await sync.terminate()
        raise
    return sync


async def _expect_periodic_transfer(peer, connection, command, address):
    transfer = peer.bumble.submit(_receive_transfer, connection, address)
    assert await transfer.receive() == "listening"
    await peer.shell.shell.run(command)
    sync = await transfer
    peer.stack.push_async_callback(peer.bumble.call, _terminate, sync)


@pytest.mark.parametrize("shell_central", [False, True], ids=["peripheral", "central"])
async def test_shell_transfers_periodic_advertising_set_info(zephyr, shell_central):
    async def main(peer):
        connection = await _connect_for_transfer(peer, shell_central)
        await peer.bumble.call(_configure_transfer_reception, connection)
        address = await shell_identity(peer.shell)
        await peer.shell.shell.run_many(
            (
                "bt adv-create nconn-nscan ext-adv identity",
                "bt per-adv-param 0030 0030",
                "bt per-adv-data 02ff4253",
                "bt per-adv on",
                "bt adv-start",
            )
        )
        await peer.shell.wait_log(r"Advertiser\[0\].* set started")
        await _expect_periodic_transfer(
            peer, connection, "bt per-adv-set-info-transfer", address
        )
        await disconnect(peer, connection)

    await zephyr.run(main)


async def _create_periodic_advertiser(device):
    advertising_set = await device.create_advertising_set(
        advertising_parameters=AdvertisingParameters(
            advertising_event_properties=AdvertisingEventProperties(
                is_connectable=False, is_scannable=False
            ),
            advertising_sid=1,
            own_address_type=hci.OwnAddressType.PUBLIC,
        ),
        periodic_advertising_parameters=PeriodicAdvertisingParameters(
            periodic_advertising_interval_min=60,
            periodic_advertising_interval_max=60,
        ),
        periodic_advertising_data=_PERIODIC_DATA,
    )
    await advertising_set.start_periodic()
    return advertising_set


async def _remove_periodic_advertiser(device, advertising_set) -> None:
    await advertising_set.stop_periodic()
    await advertising_set.stop()
    await advertising_set.remove()


async def _start_periodic_advertising(stack, host):
    """Start periodic advertising on ``host`` until ``stack`` closes."""
    advertising_set = await host.call(_create_periodic_advertiser)
    stack.push_async_callback(host.call, _remove_periodic_advertiser, advertising_set)
    return advertising_set


@pytest.mark.parametrize("shell_central", [False, True], ids=["peripheral", "central"])
async def test_shell_transfers_third_device_periodic_sync(
    zephyr_with_advertiser, shell_central
):
    async def main(peer):
        connection = await _connect_for_transfer(peer, shell_central)
        await peer.bumble.call(_configure_transfer_reception, connection)
        await _start_periodic_advertising(peer.stack, peer.advertiser)
        await peer.shell.shell.run("bt scan passive")
        await peer.shell.wait_log(rf"\[DEVICE\]: {_ADVERTISER},.*SID: 0x0?1\b")
        await peer.shell.shell.run(f"bt per-adv-sync-create {_ADVERTISER} 1")
        await peer.shell.wait_log(
            rf"PER_ADV_SYNC\[0\]: \[DEVICE\]: {_ADVERTISER} synced"
        )
        await peer.shell.shell.run("bt scan off")
        await _expect_periodic_transfer(
            peer, connection, "bt per-adv-sync-transfer", _ADVERTISER
        )
        await disconnect(peer, connection)

    await zephyr_with_advertiser.run(main)


async def _subscribe_shell(shell):
    await shell.shell.run("bt past-subscribe conn skip 0")
    await shell.wait_log("Subscribed to PAST")


async def _expect_shell_periodic_transfer(shell, address):
    prefix = rf"PER_ADV_SYNC\[\d+\]: \[DEVICE\]: {address}"
    await shell.wait_log(
        rf"{prefix} synced, Interval 0x0030 .*SD 0x{_SERVICE_DATA:04X},"
        rf" PAST peer {BUMBLE_ADDRESS}"
    )
    await shell.wait_log(rf"{prefix}, .*data length {len(_PERIODIC_DATA)}")


async def _transfer_set_info(device, advertising_set, connection) -> None:
    await advertising_set.transfer_periodic_info(connection, service_data=_SERVICE_DATA)


@pytest.mark.parametrize("shell_central", [False, True], ids=["peripheral", "central"])
async def test_shell_receives_periodic_advertising_set_info(zephyr, shell_central):
    async def main(peer):
        connection = await _connect_for_transfer(peer, shell_central)
        await _subscribe_shell(peer.shell)
        advertising_set = await _start_periodic_advertising(peer.stack, peer.bumble)
        await peer.bumble.call(_transfer_set_info, advertising_set, connection)
        await _expect_shell_periodic_transfer(peer.shell, BUMBLE_ADDRESS)
        await disconnect(peer, connection)

    await zephyr.run(main)


async def _start_scanning(device) -> None:
    await device.start_scanning(active=False)


async def _stop_scanning(device) -> None:
    await device.stop_scanning()


async def _synchronize_to_advertiser(device):
    """Synchronize to the third device and return the sync after one report."""
    sync = await device.create_periodic_advertising_sync(
        hci.Address(PERIODIC_ADVERTISER_ADDRESS, hci.AddressType.PUBLIC_DEVICE),
        1,
        sync_timeout=2,
    )
    reports = asyncio.Queue()
    sync.on(PeriodicAdvertisingSync.EVENT_PERIODIC_ADVERTISEMENT, reports.put_nowait)
    assert (await asyncio.wait_for(reports.get(), TIMEOUT)).data_bytes == _PERIODIC_DATA
    return sync


async def _terminate(device, sync) -> None:
    await sync.terminate()


async def _transfer_sync(device, sync, connection) -> None:
    await sync.transfer(connection, service_data=_SERVICE_DATA)


@pytest.mark.parametrize("shell_central", [False, True], ids=["peripheral", "central"])
async def test_shell_receives_third_device_periodic_sync(
    zephyr_with_advertiser, shell_central
):
    async def main(peer):
        connection = await _connect_for_transfer(peer, shell_central)
        await _subscribe_shell(peer.shell)
        await _start_periodic_advertising(peer.stack, peer.advertiser)
        await peer.bumble.call(_start_scanning)
        peer.stack.push_async_callback(peer.bumble.call, _stop_scanning)
        sync = await peer.bumble.call(_synchronize_to_advertiser)
        peer.stack.push_async_callback(peer.bumble.call, _terminate, sync)
        await peer.bumble.call(_transfer_sync, sync, connection)
        await _expect_shell_periodic_transfer(peer.shell, _ADVERTISER)
        await disconnect(peer, connection)

    await zephyr_with_advertiser.run(main)
