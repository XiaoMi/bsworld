# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

import mmap
import os
import socket
import struct
import tempfile
from contextlib import ExitStack

import pytest

from bsuml.vhost import VhostUserBackend

_HEADER = struct.Struct("=III")
_STATE = struct.Struct("=II")
_U64 = struct.Struct("=Q")
_ACK = struct.pack("=Q", 0)

_FEATURES = (1 << 30) | (1 << 32)
_NOTIFY_FEATURES = (1 << 3) | (1 << 5) | (1 << 14)
_CONFIG_FEATURE = 1 << 9


def _allocate_guest_memory(stack: ExitStack, size: int) -> int:
    """Return a shared, mmap-capable FD without requiring ``os.memfd_create``."""
    backing = stack.enter_context(tempfile.TemporaryFile())
    fd = backing.fileno()
    os.ftruncate(fd, size)
    return fd


class _VhostHarness:
    """Minimal vhost-user frontend driving a real VhostUserBackend over Unix sockets."""

    def __init__(
        self, tmp_path, *, name: str = "dev.sock", config: bytes | None = None
    ) -> None:
        self._stack = ExitStack()
        self.backend = VhostUserBackend(tmp_path / name, config=config)
        self.backend.listen()
        self._stack.callback(self.backend.close)
        self.frontend = self._stack.enter_context(socket.socket(socket.AF_UNIX))
        self.frontend.settimeout(1)
        self.frontend.connect(str(self.backend.path))
        self.backend.service(self.backend.read_fds)
        self.calls: socket.socket | None = None
        self.guest_calls: socket.socket | None = None
        self.memory: mmap.mmap | None = None

    def __enter__(self) -> "_VhostHarness":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stack.close()

    def request(self, number: int, payload: bytes = b"", fd: int | None = None):
        frame = _HEADER.pack(number, 9, len(payload)) + payload
        if fd is None:
            self.frontend.sendall(frame)
        else:
            socket.send_fds(self.frontend, [frame], [fd])
        return self.backend.service(self.backend.read_fds)

    def response(self, number: int, expected: bytes = _ACK) -> None:
        self.backend.service((), self.backend.write_fds)
        frame = _HEADER.pack(number, 5, len(expected)) + expected
        assert self.frontend.recv(len(frame)) == frame

    def setup_call_channel(self) -> socket.socket:
        calls, guest_calls = socket.socketpair()
        self._stack.enter_context(calls)
        self._stack.enter_context(guest_calls)
        guest_calls.settimeout(1)
        self.calls = calls
        self.guest_calls = guest_calls
        self.request(21, fd=calls.fileno())  # SET_BACKEND_REQ_FD
        self.response(21)
        return guest_calls

    def setup_memory(self) -> mmap.mmap:
        fd = _allocate_guest_memory(self._stack, 8192)
        memory = self._stack.enter_context(mmap.mmap(fd, 4096, offset=4096))
        self.memory = memory
        table = struct.pack("=IIQQQQ", 1, 0, 0x1000, 4096, 0x3000, 4096)
        self.request(5, table, fd)  # SET_MEM_TABLE
        self.response(5)
        return memory

    def setup_queue(
        self,
        index: int,
        *,
        size: int = 4,
        desc_off: int = 0x000,
        used_off: int = 0x100,
        avail_off: int = 0x200,
    ) -> None:
        self.request(8, _STATE.pack(index, size))  # SET_VRING_NUM
        self.response(8)
        self.request(
            9,
            struct.pack(
                "=IIQQQQ",
                index,
                0,
                0x3000 + desc_off,
                0x3000 + used_off,
                0x3000 + avail_off,
                0,
            ),
        )  # SET_VRING_ADDR
        self.response(9)
        self.request(18, _STATE.pack(index, 1))  # SET_VRING_ENABLE
        self.response(18)


def test_split_queue_and_inband_call(tmp_path) -> None:
    backend = VhostUserBackend(tmp_path / "hci.sock", config=b"\0" * 6)
    backend.listen()
    with ExitStack() as resources:
        resources.callback(backend.close)
        frontend = resources.enter_context(socket.socket(socket.AF_UNIX))
        frontend.settimeout(1)
        frontend.connect(str(backend.path))
        backend.service(backend.read_fds)
        calls, guest_calls = socket.socketpair()
        resources.enter_context(calls)
        resources.enter_context(guest_calls)
        guest_calls.settimeout(1)

        def request(number, payload=b"", fd=None):
            frame = _HEADER.pack(number, 9, len(payload)) + payload
            if fd is None:
                frontend.sendall(frame)
            else:
                # The fd arrives before the request header is fully readable.
                socket.send_fds(frontend, [frame[:5]], [fd])
                assert backend.service(backend.read_fds) == ()
                assert backend.write_fds == ()
                frontend.sendall(frame[5:])
            return backend.service(backend.read_fds)

        def response(number, value=_ACK):
            backend.service((), backend.write_fds)
            expect = _HEADER.pack(number, 5, len(value)) + value
            assert frontend.recv(len(expect)) == expect

        request(21, fd=calls.fileno())  # SET_BACKEND_REQ_FD
        response(21)
        config_request = struct.pack("=III", 0, 1, 0) + b"\0"
        request(24, config_request)  # GET_CONFIG
        response(24, config_request)

        fd = _allocate_guest_memory(resources, 8192)
        memory = resources.enter_context(mmap.mmap(fd, 4096, offset=4096))
        memory_table = struct.pack("=IIQQQQ", 1, 0, 0x1000, 4096, 0x3000, 4096)
        request(5, memory_table, fd)  # SET_MEM_TABLE
        response(5)
        request(8, _STATE.pack(1, 2))  # SET_VRING_NUM
        response(8)
        request(9, struct.pack("=IIQQQQ", 1, 0, 0x3000, 0x3100, 0x3200, 0))
        response(9)
        request(18, _STATE.pack(1, 1))  # SET_VRING_ENABLE
        response(18)

        # One writable chain with two pieces, posted on RX queue 1.
        struct.pack_into("<QIHH", memory, 0, 0x1300, 2, 3, 1)
        struct.pack_into("<QIHH", memory, 16, 0x1400, 4, 2, 0)
        struct.pack_into("<HHH", memory, 0x200, 0, 1, 0)
        assert request(35, _STATE.pack(1, 0)) == (1,)  # VRING_KICK

        buffer = backend.pop(1)
        assert buffer is not None
        assert buffer.capacity == 6
        backend.complete(1, buffer, buffer.write(b"event"))
        assert memory[0x300:0x302] == b"ev"
        assert memory[0x400:0x403] == b"ent"
        assert struct.unpack_from("<HHII", memory, 0x100) == (0, 1, 0, 5)
        assert backend.pop(1) is None
        response(35)

        assert backend.has_notifications
        assert not backend.notifications_pending
        assert backend.write_fds == ()
        backend.flush_notifications()
        assert not backend.has_notifications
        assert backend.notifications_pending
        backend.service((), backend.write_fds)
        assert guest_calls.recv(20) == _HEADER.pack(4, 9, 8) + _STATE.pack(1, 0)
        guest_calls.sendall(_HEADER.pack(4, 5, 8) + _ACK)
        backend.service(backend.read_fds)
        assert not backend.notifications_pending

        # Leave a completed buffer's notification unsent when replacing its ring.
        struct.pack_into("<HHHH", memory, 0x200, 0, 2, 0, 0)
        assert request(35, _STATE.pack(1, 0)) == (1,)
        buffer = backend.pop(1)
        assert buffer is not None
        backend.complete(1, buffer, buffer.write(b"again"))
        response(35)
        assert backend.has_notifications
        assert not backend.notifications_pending

        request(18, _STATE.pack(1, 0))  # SET_VRING_ENABLE
        response(18)
        request(5, memory_table, fd)  # SET_MEM_TABLE
        response(5)
        assert not backend.has_notifications
        assert not backend.notifications_pending
        backend.flush_notifications()
        assert backend.write_fds == ()


def test_feature_negotiation_and_config_bounds(tmp_path) -> None:
    with _VhostHarness(tmp_path, config=b"\x01\x02\x03\x04") as h:
        h.request(1)  # GET_FEATURES
        h.response(1, _U64.pack(_FEATURES))
        h.request(2, _U64.pack(_FEATURES))  # SET_FEATURES
        h.response(2)
        h.request(15)  # GET_PROTOCOL_FEATURES
        h.response(15, _U64.pack(_NOTIFY_FEATURES | _CONFIG_FEATURE))
        h.request(16, _U64.pack(_NOTIFY_FEATURES | _CONFIG_FEATURE))
        h.response(16)
        h.request(3)  # SET_OWNER
        h.response(3)

        # Valid config slice read.
        cfg_req = struct.pack("=III", 1, 2, 0) + b"\x00\x00"
        h.request(24, cfg_req)
        h.response(24, struct.pack("=III", 1, 2, 0) + b"\x02\x03")

        # Out-of-bounds config read fails.
        bad_cfg = struct.pack("=III", 3, 2, 0) + b"\x00\x00"
        with pytest.raises(ValueError, match="invalid virtio device config read"):
            h.request(24, bad_cfg)

        # Mismatched features are rejected.
        with pytest.raises(ValueError, match="negotiate the supported features"):
            h.request(2, _U64.pack(0))

    # Without config, GET_PROTOCOL_FEATURES omits CONFIG bit and GET_CONFIG fails.
    with _VhostHarness(tmp_path, name="no-cfg.sock", config=None) as h:
        h.request(15)
        h.response(15, _U64.pack(_NOTIFY_FEATURES))
        with pytest.raises(ValueError, match="invalid virtio device config read"):
            h.request(24, struct.pack("=III", 0, 1, 0) + b"\x00")


def test_segmented_tx_read_and_direction_enforcement(tmp_path) -> None:
    with _VhostHarness(tmp_path) as h:
        mem = h.setup_memory()
        h.setup_queue(0)
        mem[0x500:0x504] = b"hel-"
        mem[0x600:0x605] = b"world"
        # Two-segment read-only TX descriptor chain: flags=NEXT(1), then 0.
        struct.pack_into("<QIHH", mem, 0, 0x1500, 4, 1, 1)
        struct.pack_into("<QIHH", mem, 16, 0x1600, 5, 0, 0)
        struct.pack_into("<HHH", mem, 0x200, 0, 1, 0)
        assert h.request(35, _STATE.pack(0, 0)) == (0,)
        h.response(35)

        buf = h.backend.pop(0)
        assert buf is not None
        assert buf.capacity == 0
        assert buf.read() == b"hel-world"
        with pytest.raises(ValueError, match="does not fit"):
            buf.write(b"x")
        with pytest.raises(ValueError, match="completion length"):
            h.backend.complete(0, buf, 1)

        h.backend.complete(0, buf, 0)
        assert struct.unpack_from("<HHII", mem, 0x100) == (0, 1, 0, 0)
        # Completing the same buffer twice fails.
        with pytest.raises(ValueError, match="does not belong"):
            h.backend.complete(0, buf, 0)


def test_multi_queue_notifications_serialize_and_validate_acks(tmp_path) -> None:
    with _VhostHarness(tmp_path) as h:
        guest_calls = h.setup_call_channel()
        mem = h.setup_memory()
        h.setup_queue(0, desc_off=0x000, used_off=0x100, avail_off=0x200)
        h.setup_queue(1, desc_off=0x300, used_off=0x400, avail_off=0x500)

        # Post one TX buffer on queue 0 and one RX buffer on queue 1.
        mem[0x700:0x702] = b"tx"
        struct.pack_into("<QIHH", mem, 0x000, 0x1700, 2, 0, 0)
        struct.pack_into("<HHH", mem, 0x200, 0, 1, 0)
        struct.pack_into("<QIHH", mem, 0x300, 0x1800, 4, 2, 0)
        struct.pack_into("<HHH", mem, 0x500, 0, 1, 0)

        assert h.request(35, _STATE.pack(0, 0)) == (0,)
        h.response(35)
        assert h.request(35, _STATE.pack(1, 0)) == (1,)
        h.response(35)

        tx = h.backend.pop(0)
        rx = h.backend.pop(1)
        assert tx is not None and rx is not None
        with pytest.raises(ValueError, match="cannot read a guest receive buffer"):
            rx.read()
        with pytest.raises(ValueError, match="does not fit"):
            rx.write(b"12345")

        # Complete queue 1 first, then queue 0; flush_notifications sorts by index.
        h.backend.complete(1, rx, rx.write(b"rx!!"))
        h.backend.complete(0, tx, 0)
        h.backend.flush_notifications()
        assert h.backend.notifications_pending

        # Queue 0 notification is sent first; queue 1 waits for ACK.
        h.backend.service((), h.backend.write_fds)
        assert guest_calls.recv(20) == _HEADER.pack(4, 9, 8) + _STATE.pack(0, 0)
        assert h.backend.write_fds == ()

        # ACK queue 0 triggers sending queue 1.
        guest_calls.sendall(_HEADER.pack(4, 5, 8) + _ACK)
        h.backend.service(h.backend.read_fds)
        assert h.backend.notifications_pending
        assert h.backend.write_fds != ()
        h.backend.service((), h.backend.write_fds)
        assert guest_calls.recv(20) == _HEADER.pack(4, 9, 8) + _STATE.pack(1, 0)

        # Invalid ACK payload raises ValueError.
        guest_calls.sendall(_HEADER.pack(4, 5, 8) + _U64.pack(1))
        with pytest.raises(ValueError, match="interrupt acknowledgment"):
            h.backend.service(h.backend.read_fds)


@pytest.mark.parametrize(
    ("setup_case", "error_match"),
    [
        ("cycle", "invalid virtqueue descriptor chain"),
        ("oob_index", "invalid virtqueue descriptor chain"),
        ("oob_addr", "outside guest memory"),
        ("mixed_rw", "unsupported virtqueue descriptor flags"),
        ("indirect_flag", "unsupported virtqueue descriptor flags"),
        ("avail_overflow", "available index exceeds its size"),
    ],
)
def test_invalid_descriptor_chains_raise_value_error(
    tmp_path, setup_case: str, error_match: str
) -> None:
    with _VhostHarness(tmp_path) as h:
        mem = h.setup_memory()
        h.setup_queue(0, size=2)
        if setup_case == "cycle":
            struct.pack_into("<QIHH", mem, 0, 0x1500, 4, 1, 1)
            struct.pack_into("<QIHH", mem, 16, 0x1500, 4, 1, 0)
            struct.pack_into("<HHH", mem, 0x200, 0, 1, 0)
        elif setup_case == "oob_index":
            struct.pack_into("<QIHH", mem, 0, 0x1500, 4, 1, 2)
            struct.pack_into("<HHH", mem, 0x200, 0, 1, 0)
        elif setup_case == "oob_addr":
            struct.pack_into("<QIHH", mem, 0, 0x1FF0, 32, 0, 0)
            struct.pack_into("<HHH", mem, 0x200, 0, 1, 0)
        elif setup_case == "mixed_rw":
            struct.pack_into("<QIHH", mem, 0, 0x1500, 4, 1, 1)
            struct.pack_into("<QIHH", mem, 16, 0x1600, 4, 2, 0)
            struct.pack_into("<HHH", mem, 0x200, 0, 1, 0)
        elif setup_case == "indirect_flag":
            struct.pack_into("<QIHH", mem, 0, 0x1500, 4, 1 << 2, 0)
            struct.pack_into("<HHH", mem, 0x200, 0, 1, 0)
        elif setup_case == "avail_overflow":
            struct.pack_into("<QIHH", mem, 0, 0x1500, 4, 0, 0)
            struct.pack_into("<HHH", mem, 0x200, 0, 3, 0)

        assert h.request(35, _STATE.pack(0, 0)) == (0,)
        h.response(35)
        with pytest.raises(ValueError, match=error_match):
            h.backend.pop(0)


def test_reused_pending_descriptor_and_close_cleanup(tmp_path) -> None:
    sock_path = tmp_path / "cleanup.sock"
    backend = VhostUserBackend(sock_path)
    backend.listen()
    assert sock_path.exists()
    assert len(backend.read_fds) == 1
    backend.close()
    assert not sock_path.exists()
    assert backend.read_fds == ()
    assert backend.write_fds == ()
    # Repeated close is idempotent.
    backend.close()

    with _VhostHarness(tmp_path, name="reuse.sock") as h:
        mem = h.setup_memory()
        h.setup_queue(0, size=2)
        struct.pack_into("<QIHH", mem, 0, 0x1500, 4, 0, 0)
        # Available ring posts head=0 twice.
        struct.pack_into("<HHHH", mem, 0x200, 0, 2, 0, 0)
        assert h.request(35, _STATE.pack(0, 0)) == (0,)
        h.response(35)
        assert h.backend.pop(0) is not None
        with pytest.raises(ValueError, match="reused a pending virtqueue buffer"):
            h.backend.pop(0)


def test_service_refreshes_write_fds_even_when_second_message_fails(tmp_path) -> None:
    with _VhostHarness(tmp_path) as h:
        # Pipeline one valid request (queues a reply) followed by an invalid request.
        valid = _HEADER.pack(1, 9, 0)  # GET_FEATURES
        invalid = _HEADER.pack(2, 9, 8) + _U64.pack(0)  # bad SET_FEATURES
        h.frontend.sendall(valid + invalid)
        with pytest.raises(ValueError, match="negotiate the supported features"):
            h.backend.service(h.backend.read_fds)
        # Finally block must still expose the queued reply in write_fds.
        assert h.backend.write_fds != ()
        h.response(1, _U64.pack(_FEATURES))
        assert h.backend.write_fds == ()
