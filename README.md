<div align="center">

<img src="docs/images/bsworld-logo.svg" alt="BSWorld" width="200">

English | [简体中文](docs/zh-CN/README.md)

[![CI](https://github.com/XiaoMi/bsworld/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/XiaoMi/bsworld/actions/workflows/ci.yml) [![PyPI bscontroller](https://img.shields.io/pypi/v/bscontroller?label=bscontroller)](https://pypi.org/project/bscontroller/) [![PyPI bsclock](https://img.shields.io/pypi/v/bsclock?label=bsclock)](https://pypi.org/project/bsclock/) [![PyPI bs2g4phy](https://img.shields.io/pypi/v/bs2g4phy?label=bs2g4phy)](https://pypi.org/project/bs2g4phy/) [![PyPI bsuml](https://img.shields.io/pypi/v/bsuml?label=bsuml)](https://pypi.org/project/bsuml/) [![License](https://img.shields.io/github/license/XiaoMi/bsworld)](LICENSE)

</div>

BSWorld tests Bluetooth LE Hosts on Linux without radio hardware. A pytest test defines the devices and the radio conditions. Each Host connects over H4 HCI to its own BSController, and all Controllers share one simulated radio and one simulation clock.

- Test open-source Host stacks without hardware or changes to their source code.
- Repeat runs exactly. Protocol timers, radio events and test timeouts follow simulation time, not host speed.
- Set path attenuation, inject interference or WLAN traffic, or replay recorded radio activity.
- Debug with per-test console logs, HCI captures, radio captures and a shared Ellisys trace.

## Install

BSWorld needs Linux on x86_64 and Python 3.12 or newer. Build BabbleSim with every target in the [BS2G4PHY build guide](components/bs2g4phy/README.md#build-the-native-phy), and keep `BSIM_OUT_PATH` set in the shell.

Install the Python 3.12 development packages.

```sh
sudo apt-get install -y python3.12-dev python3.12-venv
```

Clone BSWorld. The guides use `BSWORLD_ROOT` for the checkout path.

```sh
git clone https://github.com/XiaoMi/bsworld.git
cd bsworld
export BSWORLD_ROOT="$PWD"
```

Install BSWorld and its components into a virtual environment.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Check the setup. The suite runs two Bumble Hosts on their own BSControllers over a BabbleSim PHY, and checks their captures.

```sh
pytest tests/integration/babblesim --require-integration -q
```

## Supported Hosts

Each suite runs the Host in a UML Guest against a Bumble peer.

| Host | Coverage |
|---|---|
| [BlueZ](tests/integration/uml/bluez/README.md) | Advertising from two Guests, scanning, connection and disconnection |
| [Zephyr Bluetooth shell](tests/integration/uml/zephyr/README.md) | Scanning, advertising, GATT, pairing, privacy, link updates, periodic advertising and sync transfer |
| [NuttX BTSak and NimBLE](tests/integration/uml/nuttx/README.md) | Advertising, scanning, recovery after interference, GATT reads, writes and notifications |
| [Apache NimBLE Linux](tests/integration/uml/nimble/README.md) | Advertising and connection |
| [TrouBLE](tests/integration/uml/trouble/README.md) | Battery Service discovery, reads and notifications in both roles |

## How it works

A Bumble Host runs in its Controller's thread. A UML Host runs in a guest process, with its time-travel scheduler and Virtio backends in the Controller thread. `topo.run(main)` runs `main()` in the simulation thread, which drives the Hosts through messages. The Controllers and the simulation thread share one BabbleSim PHY, which grants simulation time to one participant at a time. See [Simulation architecture](docs/architecture.md).

## Components

BSWorld is built from four components, each published on PyPI:

| Component | Role |
|---|---|
| [BS2G4PHY](components/bs2g4phy/README.md) | Python participants on a BabbleSim 2.4 GHz PHY: process startup, device IDs, frames, attenuation and interference |
| [BSClock](components/bsclock/README.md) | Integer microsecond scheduling on BabbleSim or a custom clock, with an asyncio adapter |
| [BSController](components/bscontroller/README.md) | A software Bluetooth LE Controller with an H4 HCI interface |
| [BSUML](components/bsuml/README.md) | User Mode Linux guests on simulation time: the time-travel calendar and a vhost-user backend for Virtio devices |

## Documentation

- [Writing tests](docs/writing-tests.md): topology, simulation time, UML Guests and radio conditions
- [Logs and captures](docs/artifacts.md): where each test writes its artifacts and how to read them
- [Simulation architecture](docs/architecture.md): threads, clocks and radio timing
- [BSWorld topology and cross-module sequence diagrams](docs/msc/bsworld.md)
- [UML Host tests](tests/integration/uml/README.md): building the Guest kernel, root filesystem and Host programs
- [Docker image](docker/README.md): running the integration suites in a container
- [Development](docs/development.md): test suites, code style, CI and releases
- [Contributing](CONTRIBUTING.md), [Code of Conduct](CODE_OF_CONDUCT.md), [Security Policy](SECURITY.md)

## License

BSWorld is licensed under the [Apache License 2.0](LICENSE). See [Third-Party Notices](THIRD_PARTY_NOTICES.md) for the software it builds on.
