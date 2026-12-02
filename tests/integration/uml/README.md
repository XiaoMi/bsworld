# UML Host tests

English | [简体中文](README.zh-CN.md)

These suites run Bluetooth Host stacks as 32-bit User Mode Linux (UML) Guests and test them against Bumble. The [Docker image](../../../docker/README.md) contains everything they need. This guide sets them up on the host machine.

## Set up

Complete the [README installation](../../../README.md#install) first, including BabbleSim.

Enable i386 packages and install the kernel build tools.

```sh
sudo dpkg --add-architecture i386
sudo apt-get update
sudo apt-get install -y bc bison flex
```

Choose where the kernel and the Guest root filesystem go. The tests find them through `BSWORLD_UML_KERNEL` and `BSWORLD_UML_ROOTFS`.

```sh
UML_DIR="$BSWORLD_ROOT/.cache/uml"
LINUX_DIR="$UML_DIR/linux-src"
mkdir -p "$UML_DIR"
export BSWORLD_UML_KERNEL="$LINUX_DIR/linux"
export BSWORLD_UML_ROOTFS="$UML_DIR/rootfs"
```

### Build the kernel

Fetch the Linux revision pinned in the [Dockerfile](../../../docker/linux.Dockerfile) and apply the [test seed patch](../../../components/uml/random-seed.patch).

```sh
LINUX_REVISION=$(sed -n 's/^ARG LINUX_REVISION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
git init "$LINUX_DIR"
git -C "$LINUX_DIR" fetch --depth=1 https://github.com/torvalds/linux.git "${LINUX_REVISION:?}"
git -C "$LINUX_DIR" checkout --detach FETCH_HEAD
git -C "$LINUX_DIR" apply "$BSWORLD_ROOT/components/uml/random-seed.patch"
```

Configure the i386 UML kernel with the [BSWorld fragment](../../../components/uml/linux.fragment) and build it.

```sh
(
  set -e
  cd "$LINUX_DIR"
  make ARCH=um SUBARCH=i386 defconfig
  scripts/kconfig/merge_config.sh -m .config "$BSWORLD_ROOT/components/uml/linux.fragment"
  make ARCH=um SUBARCH=i386 olddefconfig
  make ARCH=um SUBARCH=i386 -j"$(nproc)"
)
```

### Build the root filesystem

[rootfs.sh](../../../components/uml/rootfs.sh) extracts the Ubuntu i386 packages the Guests need, and [init.sh](../../../components/uml/init.sh) becomes the Guest's `/init`. Run both as your own user. The host machine must be Ubuntu 24.04 without extra apt sources, so that the packages match the Docker image.

```sh
sh "$BSWORLD_ROOT/components/uml/rootfs.sh" "${BSWORLD_UML_ROOTFS:?}" &&
install -m 0755 "$BSWORLD_ROOT/components/uml/init.sh" "$BSWORLD_UML_ROOTFS/init"
```

### Build the Host programs

Each suite's guide builds its Host program and installs it into the root filesystem: [BlueZ](bluez/README.md), [Zephyr Bluetooth shell](zephyr/README.md), [NuttX BTSak and NimBLE](nuttx/README.md), [Apache NimBLE Linux](nimble/README.md) and [TrouBLE](trouble/README.md).

## Run

```sh
pytest tests/integration/uml --require-integration -n auto
```

Run one suite by passing its directory. A Guest boots with 256 MiB of memory, so a test with two Guests needs up to 512 MiB, multiplied by the number of `-n` workers.

| Variable | Value | If unset or invalid |
|---|---|---|
| `BSWORLD_UML_KERNEL` | UML kernel on the host machine | The test is skipped |
| `BSWORLD_UML_ROOTFS` | Guest root directory on the host machine, with `/init` | The test is skipped |
| `BSWORLD_UML_<HOST>_BIN` | Host program, as an absolute path inside the Guest. Each suite guide lists its variable and default. | Skipped if the file is missing or not executable. Fails if the path is relative or contains `..`. |
| `BSIM_OUT_PATH` | BabbleSim build directory | The test fails |

A program installed at `$BSWORLD_UML_ROOTFS/opt/bsworld/my-shell` is selected with `/opt/bsworld/my-shell`. With `--require-integration`, a skipped test fails the run and pytest lists it under "Required integration tests skipped".

## Adding a suite

Call `add_uml_controller()` from [common.py](common.py) once per Guest before `topo.start()`. It skips the test when the kernel or the root filesystem is missing. Then open each Guest with `open_uml_guest()` in an `AsyncExitStack`, so the Guests stop before the topology. [Writing tests](../../../docs/writing-tests.md#uml-guests) describes the Guest API.

BSWorld's Guest adapter, its Virtio Bluetooth and console devices, and its scheduling on the BabbleSim clock are in [src/bsworld/uml](../../../src/bsworld/uml). The time-travel calendar and the vhost-user backend are in [BSUML](../../../components/bsuml/README.md). Their unit tests run without a kernel: `pytest tests/unit/uml`, and `pytest` in `components/bsuml`.

## How it works

The Guest boots from the read-only root filesystem. `/init` mounts writable runtime directories and starts a shell on the Virtio console. Virtio Bluetooth carries HCI packets between the Guest's `hci0` and its Controller's H4 socket.

The pytest event loop drives each Guest's clock through UML's `time-travel=ext` socket. Each Guest is scheduled on its own: when simulation time reaches its request, it runs while the test clock keeps its PHY turn, so Controllers and other PHY devices do not run until it yields. Guests due in the same microsecond run one after another. An idle Guest stops its scheduler tick, and incoming HCI packets or console input wake it.

BSWorld derives each Guest's random seed from its label and passes it to the kernel as `UML_RANDOM_SEED`.
