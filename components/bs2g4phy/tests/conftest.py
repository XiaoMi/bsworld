# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

import os

import pytest

from bs2g4phy import PhyConnection


@pytest.fixture
def endpoints(tmp_path, request):
    if not hasattr(os, 'pipe2'):
        pytest.skip('FIFO tests require os.pipe2')
    read_request, write_request = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    read_response, write_response = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    device = PhyConnection(tmp_path, 0, blocking=getattr(request, 'param', False))
    device.read_fd, device.write_fd = read_response, write_request
    device._transport._resources.callback(os.close, read_response)
    device._transport._resources.callback(os.close, write_request)
    phy = PhyConnection(tmp_path, 0)
    phy.read_fd, phy.write_fd = read_request, write_response
    phy._transport._resources.callback(os.close, read_request)
    phy._transport._resources.callback(os.close, write_response)
    try:
        yield device, phy
    finally:
        device.close()
        phy.close()
