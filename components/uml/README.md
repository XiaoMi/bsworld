# BSWorld UML Test Image Assets

This directory contains the kernel configuration, patch, and guest rootfs scripts used to build **BSWorld's UML integration-test image** (invoked by [docker/linux.Dockerfile](../../docker/linux.Dockerfile) and [tests/integration/uml/README.md](../../tests/integration/uml/README.md)).

These conventions (`BSWORLD_UML_READY`, `/opt/bsworld`, BlueZ/D-Bus setup) belong strictly to BSWorld's test image. The standalone [BSUML](../bsuml/README.md) package provides only the generic `time-travel=ext` calendar and `vhost-user` backend and remains independent of this image.

## Files

| File | Role | Inputs / Outputs |
| --- | --- | --- |
| `linux.fragment` | Kconfig fragment merged onto `ARCH=um SUBARCH=i386 defconfig` | Enables `CONFIG_UML_TIME_TRAVEL_SUPPORT`, `CONFIG_NO_HZ_IDLE`, `CONFIG_HOSTFS`, `CONFIG_DEVTMPFS`, `CONFIG_TMPFS`, `CONFIG_VIRTIO_UML`, `CONFIG_VIRTIO_CONSOLE`, and `CONFIG_BT_VIRTIO`; disables `CONFIG_UML_RANDOM`, `CONFIG_SMP`, `CONFIG_BLK_DEV_UBD`, `CONFIG_MCONSOLE`, and `CONFIG_SSL`. |
| `random-seed.patch` | Test-only patch to Linux `arch/um/os-Linux/util.c` | When `UML_RANDOM_SEED` (an unsigned 64-bit decimal integer) is set in the guest environment, `os_getrandom()` fills the buffer deterministically from SplitMix64 seeded with `UML_RANDOM_SEED` on each call. **Simulation testing only—never use for cryptographic security.** |
| `rootfs.sh` | Builds a fresh 32-bit (`i386`) guest root filesystem directory | Takes `<rootfs>` as `$1`. Downloads and unpacks `dash`, `coreutils`, `mount`, `bluez`, `dbus-daemon`, `libmbedcrypto7t64`, `libstdc++6`, and `zlib1g` via `apt-get`, creates merged-`/usr` symlinks, `/bin/sh -> dash`, `/opt/bsworld`, minimal `/etc/passwd`, `/etc/group`, and a fixed `/etc/machine-id`. Intended for a clean target directory. |
| `init.sh` | Installed at `<rootfs>/init` as guest PID 1 | Mounts `/proc`, `/sys`, and writable `tmpfs` on `/tmp` and `/run`, sets `TERM=dumb`, prints `BSWORLD_UML_READY` on the console, and execs `/bin/sh`. |

## License and Provenance

The scripts and configuration files in this directory are licensed under the [Apache License 2.0](../../LICENSE). The Linux kernel compiled with `linux.fragment` and `random-seed.patch` is licensed under GPL-2.0-only, and the packages unpacked by `rootfs.sh` are governed by their respective upstream licenses; see [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md).
