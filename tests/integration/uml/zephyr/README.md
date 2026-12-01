# Zephyr Bluetooth shell tests

The tests drive the Zephyr Bluetooth shell, built for `native_sim`, in a Guest and test it against Bumble.

| Default Guest program | Override |
|---|---|
| `/opt/bsworld/zephyr-shell` | `BSWORLD_UML_ZEPHYR_BIN` |

## Build

These steps follow the `zephyr-uml` stage of the [Dockerfile](../../../../docker/linux.Dockerfile). Install the Zephyr build dependencies.

```sh
sudo apt-get install -y \
  cmake ninja-build gperf dfu-util device-tree-compiler \
  libmagic1 libsdl2-dev python3-tk \
  wget unzip xz-utils
```

Create a Python environment for west, separate from BSWorld's.

```sh
ZEPHYR_WORKSPACE="$BSWORLD_ROOT/.cache/zephyrproject"
python3.12 -m venv "$ZEPHYR_WORKSPACE/.venv"
"$ZEPHYR_WORKSPACE/.venv/bin/python" -m pip install west
```

Fetch the pinned `ZEPHYR_REVISION`.

```sh
ZEPHYR_REVISION=$(sed -n 's/^ARG ZEPHYR_REVISION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
git init "$ZEPHYR_WORKSPACE/zephyr"
git -C "$ZEPHYR_WORKSPACE/zephyr" fetch --depth=1 \
  https://github.com/zephyrproject-rtos/zephyr "${ZEPHYR_REVISION:?}"
git -C "$ZEPHYR_WORKSPACE/zephyr" checkout --detach FETCH_HEAD
```

Fetch only the modules listed in `ZEPHYR_PROJECT_FILTER` and install their Python packages.

```sh
ZEPHYR_PROJECT_FILTER=$(sed -n 's/^ARG ZEPHYR_PROJECT_FILTER=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
(
  set -e
  . "$ZEPHYR_WORKSPACE/.venv/bin/activate"
  west init -l "$ZEPHYR_WORKSPACE/zephyr"
  cd "$ZEPHYR_WORKSPACE"
  west config manifest.project-filter -- "${ZEPHYR_PROJECT_FILTER:?}"
  west update --narrow --fetch-opt=--depth=1
  west packages pip --install
  west zephyr-export
)
```

Build the 32-bit shell with [prj.conf](prj.conf) and install it.

```sh
(
  set -e
  . "$ZEPHYR_WORKSPACE/.venv/bin/activate"
  cd "$ZEPHYR_WORKSPACE"
  ZEPHYR_TOOLCHAIN_VARIANT=host west build -b native_sim/native \
    -d build/bsworld_uml_zephyr zephyr/tests/bluetooth/shell \
    -- -DCONF_FILE="$BSWORLD_ROOT/tests/integration/uml/zephyr/prj.conf"
) && install -Dm755 "$ZEPHYR_WORKSPACE/build/bsworld_uml_zephyr/zephyr/zephyr.exe" \
  "${BSWORLD_UML_ROOTFS:?}/opt/bsworld/zephyr-shell"
```

## Run

```sh
pytest tests/integration/uml/zephyr --require-integration -n auto
```

Each test writes `zephyr.log` and the Controller captures to `uml/zephyr/` in its [log directory](../../../../docs/artifacts.md).

## Coverage

| Test file | Scenarios |
|---|---|
| [test_discovery.py](test_discovery.py) | Active and passive scanning, discovery of Zephyr advertising, Filter Accept List connections, and an LE Coded connection that switches to LE 2M |
| [test_gatt.py](test_gatt.py) | Encrypted notifications from Zephyr, and Zephyr as a GATT client reading Bumble attributes |
| [test_link.py](test_link.py) | PHY, data length and connection parameter updates, and GATT traffic after a channel map update |
| [test_security.py](test_security.py) | Bonding, RPA resolution on reconnection through undirected and directed advertising, and re-encryption |
| [test_periodic_advertising.py](test_periodic_advertising.py) | Periodic advertising and synchronization in both directions, including sync loss and recovery |
| [test_periodic_sync_transfer.py](test_periodic_sync_transfer.py) | Sending and receiving advertising set information and third-device periodic syncs in both ACL roles |
