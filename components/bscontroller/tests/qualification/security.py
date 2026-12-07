# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""Lower Tester encryption setup and encrypted ACL traffic."""

import random
from dataclasses import replace

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from bscontroller import hci
from bscontroller.linklayer import (
    LL_ENCRYPTION_IV_HALF_SIZE,
    LL_ENCRYPTION_SKD_HALF_SIZE,
    PDU_DATA_AUTHENTICATED_HEADER_MASK,
    PDU_DATA_LLID_MASK,
    PDU_DATA_MIC_SIZE,
    PDU_DATA_SN_MASK,
    PDU_HEADER_SIZE,
    ControlOpcode,
    LlId,
)
from tests.qualification.hci_rules import PROCEDURE_TIMEOUT_US
from tests.qualification.packets import (
    LOWER_CENTRAL_PUBLIC_ADDRESS,
    LOWER_PERIPHERAL_PUBLIC_ADDRESS,
)
from tests.qualification.peer import PeerLink, establish, exchange_features
from tests.support import PDU_CONTROL_ENC_REQ_SIZE, PDU_CONTROL_ENC_RSP_SIZE

ErrorCode = hci.HCI_ErrorCode
Opcode = ControlOpcode

# LL.TS.p28, printed 4.1-29: public common IR/ER value, in HCI octet order.
ROOT = bytes.fromhex('112233445566778899aabbccddeeff00')[::-1]

# Mode Setup sends 1000 zero octets in ten-octet HCI packets before and after setup.
MODE_SETUP_DATA_SIZE = 10
MODE_SETUP_TOTAL_OCTETS = 1000

# Public test vector: the Lower Tester's four-octet initialization-vector component.
IV = bytes(range(4))
# Public, fixed tester vectors; not application credentials or private keys.
LTK = bytes(range(16))
# Public test vector: the Lower Tester's eight-octet session-key-diversifier component.
SKD = bytes(range(8))
RAND = bytes(range(8))
EDIV = 0x1234


def aes(key, plaintext):
    """Core Vol 3, Part H, 2.2.1: the security function e; ``key``,
    ``plaintext`` and the result in HCI octet order."""
    encryptor = Cipher(algorithms.AES(key[::-1]), modes.ECB()).encryptor()
    return encryptor.update(plaintext[::-1])[::-1]


class EncryptedPeer(PeerLink):
    def __init__(self, link):
        self.__dict__.update(vars(link))
        # This copy maintains the connection in place of the plaintext link.
        self.tester.replace(link, self)
        self.aes = None
        self.session_key = None
        self.iv = b''
        self.tx_enabled = self.rx_enabled = False
        self.tx_counter = self.rx_counter = 0
        self.tx_sn = None
        self.tx_payload = b''
        self.ltk = LTK

    def install(self, skd, iv):
        # AES-CCM takes the session key most significant octet first.
        self.session_key = aes(self.ltk, skd)[::-1]
        self.aes = AESCCM(self.session_key, tag_length=PDU_DATA_MIC_SIZE)
        self.iv = iv
        self.tx_counter = self.rx_counter = 0
        self.tx_sn = None
        self.tx_payload = b''

    def _acknowledge(self, header):
        previous = self.sn
        super()._acknowledge(header)
        if self.sn != previous:
            self.tx_sn = None

    def nonce(self, counter, central):
        return (counter | int(central) << 39).to_bytes(5, 'little') + self.iv

    def encode(self, header, data):
        if not data or not self.tx_enabled:
            return data
        if self.tx_sn != self.sn:
            self.tx_payload = self.aes.encrypt(
                self.nonce(self.tx_counter, not self.central),
                data,
                bytes([header & PDU_DATA_AUTHENTICATED_HEADER_MASK]),
            )
            self.tx_counter += 1
            self.tx_sn = self.sn
        return self.tx_payload

    def decode(self, packet):
        header = packet.pdu[0]
        data = packet.pdu[PDU_HEADER_SIZE:]
        if not data or not self.rx_enabled:
            return packet
        duplicate = bool(header & PDU_DATA_SN_MASK) != bool(self.nesn)
        data = self.aes.decrypt(
            self.nonce(self.rx_counter - int(duplicate), self.central),
            data,
            bytes([header & PDU_DATA_AUTHENTICATED_HEADER_MASK]),
        )
        self.rx_counter += int(not duplicate)
        return replace(packet, pdu=bytes([header, len(data)]) + data)


def _encryption_changed(handle):
    return lambda packet: (
        isinstance(packet, hci.HCI_Encryption_Change_Event)
        and packet.connection_handle == handle
    )


async def enable_encryption(ut, handle):
    """Upper Tester steps: the Central's Host starts encryption; return the
    event that reports it done."""
    await ut.command(hci.HCI_LE_Enable_Encryption_Command(handle, RAND, EDIV, LTK))
    return await ut.event(_encryption_changed(handle), within_us=PROCEDURE_TIMEOUT_US)


async def answer_key_request(ut, handle):
    """Upper Tester steps: the Peripheral's Host gives the key the Controller asks
    for; return the request and the event that reports encryption done."""
    request = await ut.event(
        hci.HCI_LE_Long_Term_Key_Request_Event, within_us=PROCEDURE_TIMEOUT_US
    )
    await ut.command(hci.HCI_LE_Long_Term_Key_Request_Reply_Command(handle, LTK))
    return request, await ut.event(
        _encryption_changed(handle), within_us=PROCEDURE_TIMEOUT_US
    )


async def start_encryption(tester, link, *, parameter_request=None):
    """Encrypt ``link``.

    The Upper Tester starts it as a Central, or gives the key the
    Peripheral asks for; the Lower Tester runs the LL handshake.
    """
    if link.central:
        run = tester.ut.perform(enable_encryption, link.handle)
        request = await link.control(Opcode.LL_ENC_REQ, response=parameter_request)
        assert request[1:9] == RAND and int.from_bytes(request[9:11], 'little') == EDIV
        link.install(request[11:19] + SKD, request[19:23] + IV)
        await link.exchange(bytes([Opcode.LL_ENC_RSP]) + SKD + IV, llid=LlId.CONTROL)
        link.rx_enabled = True
        await link.exchange(bytes([Opcode.LL_START_ENC_REQ]), llid=LlId.CONTROL)
        assert await link.control(Opcode.LL_START_ENC_RSP) == bytes(
            [Opcode.LL_START_ENC_RSP]
        )
        link.tx_enabled = True
        await link.exchange(bytes([Opcode.LL_START_ENC_RSP]), llid=LlId.CONTROL)
    else:
        run = tester.ut.perform(answer_key_request, link.handle)
        # The Host must be ready for the key request before it comes.
        await tester.ut.running(run, serving=(link,))
        response = await link.control(
            Opcode.LL_ENC_RSP,
            bytes([Opcode.LL_ENC_REQ]) + RAND + EDIV.to_bytes(2, 'little') + SKD + IV,
        )
        link.install(SKD + response[1:9], IV + response[9:13])
        assert await link.control(Opcode.LL_START_ENC_REQ) == bytes(
            [Opcode.LL_START_ENC_REQ]
        )
        link.tx_enabled = link.rx_enabled = True
        assert await link.control(
            Opcode.LL_START_ENC_RSP, bytes([Opcode.LL_START_ENC_RSP])
        ) == bytes([Opcode.LL_START_ENC_RSP])
    await link.exchange()
    event = await tester.ut.finish(run, serving=(link,))
    if not link.central:
        request, event = event
        assert (
            request.connection_handle == link.handle
            and request.random_number == RAND
            and request.encryption_diversifier == EDIV
        )
    assert event.status == ErrorCode.SUCCESS
    assert (
        event.encryption_enabled
        == hci.HCI_Encryption_Change_Event.Enabled.E0_OR_AES_CCM
    )


class SecurityPeer(EncryptedPeer):
    def __init__(self, link):
        super().__init__(link)
        self.received_data = []
        self.received_controls = []
        self.termination_received = False
        self.last_new_mic_tx_us = None
        self.generator = random.Random(0)
        # The Rand and EDIV that identify ``ltk``, and the Lower Tester's
        # SKD and IV halves of the session ``begin_encryption`` starts.
        self.rand, self.ediv = RAND, EDIV
        self.skd_component = self.iv_component = None

    async def send(self, channel, data, llid, start):
        new_mic = self.tx_enabled and data and self.tx_sn != self.sn
        await super().send(channel, data, llid, start)
        if new_mic:
            self.last_new_mic_tx_us = self.last_sent_end_us - 1

    def decode(self, packet):
        packet = super().decode(packet)
        if packet.pdu[0] & PDU_DATA_LLID_MASK == LlId.CONTROL:
            self.received_controls.append((packet, self.rx_enabled))
        if (
            packet.pdu[0] & PDU_DATA_LLID_MASK == LlId.CONTROL
            and len(packet.pdu) > PDU_HEADER_SIZE
            and packet.pdu[PDU_HEADER_SIZE] == Opcode.LL_TERMINATE_IND
        ):
            self.termination_received = True
        if (
            packet.pdu[0] & PDU_DATA_LLID_MASK != LlId.CONTROL
            and packet.pdu[PDU_HEADER_SIZE:]
        ):
            self.received_data.append((packet.pdu[PDU_HEADER_SIZE:], self.rx_enabled))
        return packet


async def begin_encryption(tester, link, *, refresh=False):
    """Stop after ENC_REQ reception (Central) or ENC_RSP/LTK request (Peripheral)."""
    link.skd_component = link.generator.randbytes(LL_ENCRYPTION_SKD_HALF_SIZE)
    link.iv_component = link.generator.randbytes(LL_ENCRYPTION_IV_HALF_SIZE)
    if link.central:
        if not refresh:
            await tester.ut.command(
                hci.HCI_LE_Enable_Encryption_Command(
                    link.handle, link.rand, link.ediv, link.ltk
                ),
                serving=(link,),
            )
        request = await link.control(Opcode.LL_ENC_REQ)
        assert len(request) == PDU_CONTROL_ENC_REQ_SIZE
        assert (
            request[1:9] == link.rand
            and int.from_bytes(request[9:11], 'little') == link.ediv
        )
        dhk = aes(ROOT, (2).to_bytes(16, 'little'))
        div = int.from_bytes(request[9:11], 'little') ^ int.from_bytes(
            aes(dhk, request[1:9] + bytes(8))[:2], 'little'
        )
        assert aes(ROOT, div.to_bytes(16, 'little')) == link.ltk
        link.install(
            request[11:19] + link.skd_component, request[19:23] + link.iv_component
        )
    else:
        response = await link.control(
            Opcode.LL_ENC_RSP,
            bytes([Opcode.LL_ENC_REQ])
            + link.rand
            + link.ediv.to_bytes(2, 'little')
            + link.skd_component
            + link.iv_component,
        )
        assert len(response) == PDU_CONTROL_ENC_RSP_SIZE
        event = await tester.ut.event(
            hci.HCI_LE_Long_Term_Key_Request_Event, serving=(link,)
        )
        assert event.connection_handle == link.handle
        assert (
            event.random_number == link.rand
            and event.encryption_diversifier == link.ediv
        )
        link.install(
            link.skd_component + response[1:9], link.iv_component + response[9:13]
        )


async def exchange_security_features(link, *, ping=True, extended_reject=False):
    features = hci.LeFeatureMask.LE_ENCRYPTION
    if ping:
        features |= hci.LeFeatureMask.LE_PING
    if extended_reject:
        features |= hci.LeFeatureMask.EXTENDED_REJECT_INDICATION
    await exchange_features(link, features)


async def finish_encryption(tester, link, *, refresh=False, check_event=True):
    expect_no_encryption_result(tester)
    received_before = len(link.received_data)
    if link.central:
        await link.exchange(
            bytes([Opcode.LL_ENC_RSP]) + link.skd_component + link.iv_component,
            llid=LlId.CONTROL,
        )
        link.rx_enabled = True
        packet = await link.exchange(
            bytes([Opcode.LL_START_ENC_REQ]), llid=LlId.CONTROL
        )
        assert packet.pdu[0] & PDU_DATA_LLID_MASK == LlId.CONTINUATION
        assert packet.pdu[PDU_HEADER_SIZE:] == b''
        assert await link.control(Opcode.LL_START_ENC_RSP, check_ack=True) == bytes(
            [Opcode.LL_START_ENC_RSP]
        )
        assert len(link.received_data) == received_before, (
            'user data sent before encryption completed'
        )
        expect_no_encryption_result(tester)
        link.tx_enabled = True
        await link.exchange(bytes([Opcode.LL_START_ENC_RSP]), llid=LlId.CONTROL)
    else:
        result = await tester.ut.command(
            hci.HCI_LE_Long_Term_Key_Request_Reply_Command(link.handle, link.ltk),
            serving=(link,),
        )
        assert result.connection_handle == link.handle
        assert await link.control(Opcode.LL_START_ENC_REQ) == bytes(
            [Opcode.LL_START_ENC_REQ]
        )
        await link.exchange()
        link.tx_enabled = link.rx_enabled = True
        assert await link.control(
            Opcode.LL_START_ENC_RSP,
            bytes([Opcode.LL_START_ENC_RSP]),
            check_ack=True,
        ) == bytes([Opcode.LL_START_ENC_RSP])
        assert len(link.received_data) == received_before, (
            'queued data leaked before refresh completed'
        )
    await link.exchange()
    if not check_event:
        # Event-version procedures verify their own mask-dependent HCI result.
        return
    event = await tester.ut.event(
        hci.HCI_Encryption_Key_Refresh_Complete_Event
        if refresh
        else hci.HCI_Encryption_Change_Event,
        serving=(link,),
    )
    assert event.status == ErrorCode.SUCCESS and event.connection_handle == link.handle
    if not refresh:
        assert (
            event.encryption_enabled
            == hci.HCI_Encryption_Change_Event.Enabled.E0_OR_AES_CCM
        )
    expect_no_encryption_result(tester)


async def prepare_encryption_keys(tester):
    """Exercise the HCI key-calculation boundary, independently checking AES."""
    div = int.from_bytes(
        (await tester.ut.command(hci.HCI_LE_Rand_Command())).random_number[:2], 'little'
    )
    rand = (await tester.ut.command(hci.HCI_LE_Rand_Command())).random_number

    async def encrypt(key, plaintext):
        result = await tester.ut.command(hci.HCI_LE_Encrypt_Command(key, plaintext))
        assert result.encrypted_data == aes(key, plaintext)
        return result.encrypted_data

    dhk = await encrypt(ROOT, (2).to_bytes(16, 'little'))
    y = int.from_bytes((await encrypt(dhk, rand + bytes(8)))[:2], 'little')
    ediv = div ^ y
    recovered_div = ediv ^ int.from_bytes(aes(dhk, rand + bytes(8))[:2], 'little')
    assert recovered_div == div
    ltk = await encrypt(ROOT, div.to_bytes(16, 'little'))
    assert ltk == aes(ROOT, recovered_div.to_bytes(16, 'little'))
    return (rand, ediv, ltk)


def expect_no_encryption_result(tester):
    assert not any(
        isinstance(
            event,
            (
                hci.HCI_Encryption_Change_Event,
                hci.HCI_Encryption_Key_Refresh_Complete_Event,
            ),
        )
        for event in tester.ut.events
    ), 'encryption result reported before the required handshake completed'


async def establish_security_link(
    tester, central, *, random_address=False, random_peer=True
):
    rand, ediv, ltk = await prepare_encryption_keys(tester)
    address = None
    peer = LOWER_PERIPHERAL_PUBLIC_ADDRESS if central else LOWER_CENTRAL_PUBLIC_ADDRESS
    if random_address:
        irk = aes(ROOT, (1).to_bytes(16, 'little'))
        prand = bytes.fromhex('948170')
        address = hci.Address(
            aes(irk, prand + bytes(13))[:3] + prand, hci.AddressType.RANDOM_DEVICE
        )
        assert address.is_resolvable
        if random_peer:
            peer = hci.Address('C0:11:22:33:44:55', hci.AddressType.RANDOM_DEVICE)
    link = SecurityPeer(
        await establish(
            tester,
            central=central,
            peer_address=peer,
            random=random_address,
            random_address=address,
            interval=8,
            timeout=30,
        )
    )
    link.rand, link.ediv, link.ltk = (rand, ediv, ltk)
    link.generator.seed(rand)
    return link
