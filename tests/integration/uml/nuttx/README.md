# NuttX tests

The tests run two NuttX `sim` builds in Guests: BTSak, a Bluetooth test shell, and the NuttX port of NimBLE.

| Suite | NuttX configuration | Default Guest program | Override |
|---|---|---|---|
| [BTSak](test_btsak.py) | `sim:bthcisock` | `/opt/bsworld/nuttx-btsak` | `BSWORLD_UML_NUTTX_BIN` |
| [NimBLE](test_nimble.py) | `sim:nimble` | `/opt/bsworld/nuttx-nimble` | `BSWORLD_UML_NUTTX_NIMBLE_BIN` |

## Build

These steps follow the `nuttx-uml` stage of the [Dockerfile](../../../../docker/linux.Dockerfile). Install the NuttX build dependencies. `kconfig-frontends` provides `kconfig-tweak`, and `lib32z1-dev` provides the 32-bit zlib that `sim:nimble` needs.

```sh
sudo apt-get install -y \
  autoconf automake bison flex gettext texinfo gperf libtool pkg-config \
  libncurses-dev xxd genromfs kconfig-frontends \
  libgmp-dev libmpc-dev libmpfr-dev libisl-dev binutils-dev libelf-dev \
  libexpat1-dev picocom u-boot-tools util-linux \
  cmake ninja-build wget unzip xz-utils lib32z1-dev
```

Install Kconfiglib in the BSWorld virtual environment.

```sh
python -m pip install kconfiglib
```

Choose the source directories and read the pinned `NUTTX_REVISION` and `NUTTX_APPS_REVISION`.

```sh
NUTTX_CACHE="$BSWORLD_ROOT/.cache/nuttx"
NUTTX_DIR="$NUTTX_CACHE/nuttx"
NUTTX_APPS_DIR="$NUTTX_CACHE/nuttx-apps"
NUTTX_NIMBLE_DIR="$NUTTX_CACHE/nuttx-nimble"
NUTTX_NIMBLE_APPS_DIR="$NUTTX_CACHE/nuttx-nimble-apps"
NUTTX_REVISION=$(sed -n 's/^ARG NUTTX_REVISION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
NUTTX_APPS_REVISION=$(sed -n 's/^ARG NUTTX_APPS_REVISION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
```

Fetch NuttX and NuttX Apps.

```sh
git init "$NUTTX_DIR"
git -C "$NUTTX_DIR" fetch --depth=1 https://github.com/apache/nuttx.git "${NUTTX_REVISION:?}"
git -C "$NUTTX_DIR" checkout --detach FETCH_HEAD
git init "$NUTTX_APPS_DIR"
git -C "$NUTTX_APPS_DIR" fetch --depth=1 https://github.com/apache/nuttx-apps.git "${NUTTX_APPS_REVISION:?}"
git -C "$NUTTX_APPS_DIR" checkout --detach FETCH_HEAD
```

NuttX builds inside its source tree, so the NimBLE configuration gets its own copies.

```sh
git clone "$NUTTX_DIR" "$NUTTX_NIMBLE_DIR"
git clone "$NUTTX_APPS_DIR" "$NUTTX_NIMBLE_APPS_DIR"
```

Build and install BTSak.

```sh
(
  cd "$NUTTX_DIR" &&
  ./tools/configure.sh -l -a "$(realpath --relative-to=. "$NUTTX_APPS_DIR")" sim:bthcisock &&
  kconfig-tweak --file .config -e SIM_M32 -d BLUETOOTH_SMP_SELFTEST &&
  make olddefconfig &&
  make -j"$(nproc)" &&
  install -Dm755 nuttx "${BSWORLD_UML_ROOTFS:?}/opt/bsworld/nuttx-btsak"
)
```

Build and install NimBLE.

```sh
(
  cd "$NUTTX_NIMBLE_DIR" &&
  ./tools/configure.sh -l -a "$(realpath --relative-to=. "$NUTTX_NIMBLE_APPS_DIR")" sim:nimble &&
  kconfig-tweak --file .config -e SIM_M32 \
    -d NIMBLE_PORTING_EXAMPLE -d EXAMPLES_NIMBLE \
    -e EXAMPLES_NIMBLE_BLEPRPH -e EXAMPLES_NIMBLE_BLECENT \
    -e NIMBLE_ROLE_PERIPHERAL -e NIMBLE_ROLE_CENTRAL -e NIMBLE_ROLE_OBSERVER &&
  make olddefconfig &&
  make -j"$(nproc)" &&
  install -Dm755 nuttx "${BSWORLD_UML_ROOTFS:?}/opt/bsworld/nuttx-nimble"
)
```

## Run

```sh
pytest tests/integration/uml/nuttx --require-integration -n auto
```

Run one suite with `tests/integration/uml/nuttx/test_btsak.py` or `test_nimble.py`. Single-Guest tests write their Guest logs and captures to `uml/nuttx/` in the [log directory](../../../../docs/artifacts.md). The interference test uses `uml/nuttx-protected/` and `uml/nuttx-jammed/`.

## Coverage

BTSak:

- Bumble receives connectable NuttX advertising.
- NuttX detects one or two Bumble advertisers.
- With interference aimed at one of two NuttX scanners, the other keeps detecting the advertiser, and the jammed one detects it after the interference ends.

NimBLE:

- With `bleprph`, NuttX is the Peripheral. Bumble connects, reads Battery Level and receives a notification.
- With `blecent`, NuttX is the Central. It connects to Bumble, discovers services, reads and writes Alert Notification characteristics and receives a Battery Level notification.
