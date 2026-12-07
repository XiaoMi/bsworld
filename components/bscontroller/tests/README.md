# BSController tests

| Directory | Coverage | Test environment |
|---|---|---|
| `unit/` | Controller algorithms, state ownership, scheduling, and FIFO, thread, and clock behavior, grouped by implementation module. | Python test environment. |
| `qualification/` | HCI and Link Layer cases in `hci/` and `ll/`, grouped by specification chapter and exercised with independent testers, plus Lower Tester regressions in `peer_test.py`. | BabbleSim for every case that uses the radio. Without it, only the HCI cases that need no radio run. |

See the [protocol test guide](qualification/PROTOCOL.md) for coverage by chapter, log locations, and how to interpret results.

## Run

Install the test dependencies as described in [Develop from source](../README.md#develop-from-source). Run the commands from `components/bscontroller/`.

```sh
# Self-contained implementation checks.
python -m pytest tests/unit/ -n auto -v
```

For RF cases, use a BabbleSim build with the `ext_2G4_phy_v1`, `ext_2G4_modem_BLE_simple` and `ext_2G4_channel_multiatt` targets from the [BS2G4PHY build guide](../../bs2g4phy/README.md#build-the-native-phy).

```sh
export BSIM_OUT_PATH=/path/to/bsim/build
python -m pytest tests/qualification -n auto -v -rs

# Full BSController regression.
python -m pytest tests/ -n auto -v
```

RF cases skip when `BSIM_OUT_PATH` is unset. If a path is set, an RF case reports an error when the build lacks one of these outputs or the PHY cannot run.

## Parallel execution

The `[test]` extra includes pytest-xdist. The commands above use `-n auto` to select the worker count. Use `-n 4` for a fixed count. The pytest configuration selects `--dist worksteal`, so idle workers take cases still queued for busy ones; it needs pytest-xdist loaded, so run serially with `-n 0` rather than `-p no:xdist`.

Each RF case has its own PHY process, simulation ID, FIFOs, packet dumps, and protocol logs. Separate simulations can reuse RF channels and device addresses.

Give each concurrent pytest invocation a distinct directory if you set `--basetemp` explicitly.
