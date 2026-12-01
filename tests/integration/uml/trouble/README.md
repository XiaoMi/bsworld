# TrouBLE tests

The tests run TrouBLE's upstream Linux Battery Service examples in a Guest. The examples open `hci0` through the Linux HCI User Channel.

| Role | Default Guest program | Override |
|---|---|---|
| Central | `/opt/bsworld/trouble/ble_bas_central` | `BSWORLD_UML_TROUBLE_CENTRAL_BIN` |
| Peripheral | `/opt/bsworld/trouble/ble_bas_peripheral` | `BSWORLD_UML_TROUBLE_PERIPHERAL_BIN` |

## Build

Install [rustup](https://rustup.rs/). These steps follow the `trouble-uml` stage of the [Dockerfile](../../../../docker/linux.Dockerfile).

Install the pinned Rust toolchain for i686.

```sh
TROUBLE_RUST_VERSION=$(sed -n 's/^ARG TROUBLE_RUST_VERSION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
rustup toolchain install "${TROUBLE_RUST_VERSION:?}" --profile minimal --target i686-unknown-linux-gnu
```

Fetch the pinned TrouBLE revision.

```sh
TROUBLE_DIR="$BSWORLD_ROOT/.cache/trouble"
TROUBLE_REVISION=$(sed -n 's/^ARG TROUBLE_REVISION=//p' "$BSWORLD_ROOT/docker/linux.Dockerfile")
git init "$TROUBLE_DIR"
git -C "$TROUBLE_DIR" fetch --depth=1 https://github.com/embassy-rs/trouble.git "${TROUBLE_REVISION:?}"
git -C "$TROUBLE_DIR" checkout --detach FETCH_HEAD
```

Build both examples and install them into the Guest root filesystem.

```sh
(
  cd "$TROUBLE_DIR/examples/linux" &&
  CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 \
    cargo "+$TROUBLE_RUST_VERSION" build --locked --release --target i686-unknown-linux-gnu \
      --bin ble_bas_central --bin ble_bas_peripheral &&
  install -Dm755 -t "${BSWORLD_UML_ROOTFS:?}/opt/bsworld/trouble" \
    target/i686-unknown-linux-gnu/release/ble_bas_central \
    target/i686-unknown-linux-gnu/release/ble_bas_peripheral
)
```

## Run

```sh
pytest tests/integration/uml/trouble --require-integration
```

Each test writes `trouble.log` and the TrouBLE Controller captures to `uml/trouble/`, and the Bumble captures to `bumble/central/` or `bumble/peripheral/`, in its [log directory](../../../../docs/artifacts.md).

## Coverage

[test_trouble.py](test_trouble.py) uses the Battery Service in both roles.

- TrouBLE as Peripheral: Bumble connects, discovers the service, reads Battery Level and receives notifications.
- TrouBLE as Central: TrouBLE connects to Bumble, subscribes to Battery Level, reads it and receives a notification.
