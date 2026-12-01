# BlueZ tests

The tests drive Ubuntu 24.04's i386 BlueZ with `bluetoothctl`. Each Guest runs its own D-Bus and `bluetoothd`. [rootfs.sh](../../../../components/uml/rootfs.sh) already installs BlueZ in the [UML root filesystem](../README.md#build-the-root-filesystem).

## Build

Install the configuration that `bluetoothd` reads at startup.

```sh
install -Dm644 "$BSWORLD_ROOT/tests/integration/uml/bluez/main.conf" \
  "${BSWORLD_UML_ROOTFS:?}/opt/bsworld/bluez.conf"
```

## Run

```sh
pytest tests/integration/uml/bluez --require-integration
```

Each test writes its Guest logs and captures to `uml/bluez/` in its [log directory](../../../../docs/artifacts.md), with one subdirectory per Guest in the advertising test.

## Coverage

| Test | Checks |
|---|---|
| `test_uml_bluez_guests_advertise_to_bumble_observer` | In two Guests, `bluetoothctl` lists the Controller as powered. One Bumble observer receives each Guest's advertisements with the expected name and address. |
| `test_uml_bluez_scans_and_connects_bumble_peripheral` | BlueZ discovers a Bumble peripheral, connects and disconnects. |
