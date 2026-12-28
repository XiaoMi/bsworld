# Copyright 2026 Xiaomi Corporation
# SPDX-License-Identifier: Apache-2.0

"""User Mode Linux guests on simulation time.

Two independent public modules: `bsuml.timetravel`, the calendar side of UML's
time-travel protocol, and `bsuml.vhost`, a vhost-user backend for UML's
Virtio devices. Neither imports the other.
"""
