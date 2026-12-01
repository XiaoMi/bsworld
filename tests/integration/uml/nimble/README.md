# Apache NimBLE Linux tests

The test runs the upstream NimBLE Linux example as a Peripheral in a Guest, with Bumble as the Central.

| Default Guest program | Override |
|---|---|
| `/opt/bsworld/nimble-linux` | `BSWORLD_UML_NIMBLE_BIN` |

## Build

These steps follow the `nimble-linux` stage of the [Dockerfile](../../../../docker/linux.Dockerfile). Install the 32-bit Mbed TLS headers and fetch the pinned `NIMBLE_REVISION`.

```sh
sudo apt-get install -y libmbedtls-dev:i386

NIMBLE_DIR="$BSWORLD_ROOT/.cache/nimble"
NIMBLE_REVISION=$(sed -n 's/^ARG NIMBLE_REVISION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
git init "$NIMBLE_DIR"
git -C "$NIMBLE_DIR" fetch --depth=1 https://github.com/apache/mynewt-nimble.git "${NIMBLE_REVISION:?}"
git -C "$NIMBLE_DIR" checkout --detach FETCH_HEAD
```

Build the example without the Makefile's `ccache` wrapper and install it.

```sh
make -C "$NIMBLE_DIR/porting/examples/linux" CC=gcc CXX=g++ -j"$(nproc)" &&
install -Dm755 "$NIMBLE_DIR/porting/examples/linux/nimble-linux" \
  "${BSWORLD_UML_ROOTFS:?}/opt/bsworld/nimble-linux"
```

## Run

```sh
pytest tests/integration/uml/nimble --require-integration
```

The test writes `uml_nimble.log` and the Controller captures to `uml/nimble/` in its [log directory](../../../../docs/artifacts.md).

## Coverage

[test_uml_nimble_linux_advertises_and_accepts_connection](test_uml_nimble_linux.py): Bumble discovers the `nimble` advertiser at `AA:BB:CC:DD:EE:FE`, connects and disconnects.
