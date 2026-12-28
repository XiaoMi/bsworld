# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pair and reconnect using bonded identities."""

from tests.integration.uml.common import require_bumble
from tests.integration.uml.zephyr.shell import shell_identity

require_bumble()

from bumble import crypto, hci, pairing  # noqa: E402
from tests.integration.uml.zephyr.peer import (  # noqa: E402
    BUMBLE_ADDRESS,
    TIMEOUT,
    bumble_address,
    disconnect,
)


async def _use_initial_rpa(device) -> hci.Address:
    """Pair with a public identity, from a fixed resolvable private address."""
    device.pairing_config_factory = lambda _: pairing.PairingConfig(
        mitm=False, identity_address_type=pairing.PairingConfig.AddressType.PUBLIC
    )
    prand = bytes.fromhex("102040")
    initial_rpa = hci.Address(crypto.ah(device.irk, prand) + prand)
    await device.send_sync_command(
        hci.HCI_LE_Set_Random_Address_Command(random_address=initial_rpa)
    )
    device.random_address = initial_rpa
    return initial_rpa


async def _connect_from_rpa(device, address):
    return await device.connect(
        address, own_address_type=hci.OwnAddressType.RANDOM, timeout=TIMEOUT
    )


async def _pair(device, connection) -> None:
    await connection.pair()


async def _resolve_in_controller(device) -> None:
    device.address_resolution_offload = True
    await device.refresh_resolving_list()
    # Require the Controller event to carry the resolved identity.
    device.address_resolver = None
    await device.send_sync_command(
        hci.HCI_LE_Set_Address_Resolution_Enable_Command(address_resolution_enable=1)
    )


async def _reconnect(device, address):
    return await device.connect(
        address,
        own_address_type=hci.OwnAddressType.RESOLVABLE_OR_PUBLIC,
        timeout=TIMEOUT,
    )


async def _check_resolved_and_encrypt(device, connection, address, initial_rpa):
    assert connection.peer_address == address
    assert connection.peer_address.is_resolved
    assert connection.peer_resolvable_address.is_resolvable
    assert connection.self_resolvable_address.is_resolvable
    assert connection.self_resolvable_address != initial_rpa
    await connection.encrypt()


async def test_shell_resolves_bonded_peer_during_rpa_reconnection(
    zephyr_with_privacy_peer,
):
    async def main(peer):
        shell, bumble = peer.shell, peer.bumble
        address = bumble_address(await shell_identity(shell))
        initial_rpa = await bumble.call(_use_initial_rpa)
        await shell.shell.run("bt advertise on identity")
        await shell.wait_log("Advertising started")
        connection = await bumble.call(_connect_from_rpa, address)
        await shell.wait_log(
            f"Connected: R:{initial_rpa.to_string(with_type_qualifier=False)}"
        )
        await bumble.call(_pair, connection)
        await shell.wait_log(f"Bonded with {BUMBLE_ADDRESS}")
        await disconnect(peer, connection)
        await shell.shell.run("bt advertise off")
        await shell.wait_log("Advertising stopped")

        await bumble.call(_resolve_in_controller)

        async def reconnect():
            connection = await bumble.call(_reconnect, address)
            await shell.wait_log(f"Connected: {BUMBLE_ADDRESS}")
            await bumble.call(
                _check_resolved_and_encrypt, connection, address, initial_rpa
            )
            await shell.wait_log(r"Security changed: .* level 2")
            await disconnect(peer, connection)

        await shell.shell.run("bt advertise on")
        await shell.wait_log("Advertising started")
        await reconnect()
        await shell.shell.run("bt advertise off")
        await shell.wait_log("Advertising stopped")

        await shell.shell.run(
            f"bt adv-create conn-nscan ext-adv directed {BUMBLE_ADDRESS} low dir-rpa"
        )
        await shell.wait_log("Created adv id: 0")
        await shell.shell.run("bt adv-start")
        await shell.wait_log(r"Advertiser\[0\].* set started")
        await reconnect()

    await zephyr_with_privacy_peer.run(main)
