# BSController

BSController is a software Bluetooth LE Controller for developing and testing Host stacks. Connect a Host over standard H4 HCI and run several Controllers on a shared [BabbleSim PHY](https://babblesim.github.io/) to test discovery, connections, or ISO traffic. Each run can record both HCI and radio traffic.

## Install the Python package

Follow the [BS2G4PHY native build guide](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#build-the-native-phy) and build the additional `multiatt` target for `bscontroller serve`, the samples, and the RF tests.

Install BSController from PyPI in your project environment.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install bscontroller
```

See [Develop from source](https://github.com/XiaoMi/bsworld/tree/main/components/bscontroller#develop-from-source) to install a repository checkout.

## Verify the installation

The HCI Reset sample starts a Controller on the native PHY, sends an H4 command over a Unix socket, and checks the Command Complete response.

Download [hci_reset.py](https://github.com/XiaoMi/bsworld/blob/main/components/bscontroller/samples/hci_reset.py) or use `samples/hci_reset.py` from the source distribution. Run it with `BSIM_OUT_PATH` set to the BabbleSim build.

```sh
export BSIM_OUT_PATH=/path/to/babblesim/build
python hci_reset.py
```

```text
HCI Reset Command Complete: 04 0e 04 01 03 0c 00
```

## Standalone Controller

`bscontroller serve` starts a BabbleSim PHY and exposes H4 HCI on a Unix socket. Point the Host at the socket path. Set `BSIM_OUT_PATH` to your BabbleSim build or pass `--bsim-dir`. Without either, `serve` exits with status 1.

```sh
export BSIM_OUT_PATH=/path/to/babblesim/build
bscontroller serve --hci-socket /tmp/radio.sock
```

Pass multiple paths to `--hci-socket`, such as `--hci-socket /tmp/radio0.sock /tmp/radio1.sock`, to run Controllers on a shared PHY. Each socket gets its own Controller, named `hci0`, `hci1`, and so on. Public addresses increment from `--address`, which defaults to `F0:F1:F2:F3:F4:01`.

Each socket accepts one Host connection. When that Host disconnects, its Controller stops and removes the socket. `serve` exits after the last Controller stops. To reconnect a Host, start `serve` again. If a socket path already exists, `serve` exits with status 1.

`--log-dir` receives the PHY log `phy.log` and defaults to `/tmp/<sim-id>`. `--sim-id` names the simulation and defaults to `bscontroller_` followed by 12 random hex digits. Add [`--capture-air`](https://github.com/XiaoMi/bsworld/tree/main/components/bscontroller#hci-and-radio-captures) to also record HCI and radio traffic there.

### Using BSController with BlueZ

Install BlueZ and `socat`, then start two Controllers in real time to discover one adapter from the other.

Simulation time advances as fast as the machine allows by default. For a Host that uses wall-clock timers, add `--realtime` to keep simulation time in step with wall-clock time.

```sh
sudo apt-get install -y bluez socat
bscontroller serve --hci-socket /tmp/radio0.sock /tmp/radio1.sock --realtime
```

Once `serve` lists both sockets, use `socat` to create a pseudo-terminal for each socket, then attach each terminal as an HCI UART device with BlueZ's `btattach`. Run each command in its own terminal.

```sh
socat PTY,link=/tmp/bscontroller-tty0,rawer UNIX-CONNECT:/tmp/radio0.sock
socat PTY,link=/tmp/bscontroller-tty1,rawer UNIX-CONNECT:/tmp/radio1.sock
sudo btattach -B "$(readlink -f /tmp/bscontroller-tty0)" -P h4
sudo btattach -B "$(readlink -f /tmp/bscontroller-tty1)" -P h4
```

Each `btattach` registers one Controller as an adapter with the running `bluetoothd`. Start `bluetoothctl` and enter these commands to advertise from the second Controller and scan from the first. BlueZ may number the adapters differently from `serve`, so select them by address. Stopping `socat` closes the socket connection and stops that Controller.

```text
list
select F0:F1:F2:F3:F4:02
power on
advertise on
select F0:F1:F2:F3:F4:01
power on
scan le
```

## Using BSController from Python

Create one `RadioController` per Host while a `SimulationEventLoop` is running, then run the Host inside `async with RadioSession(simulation, controllers):` with a `bs2g4phy.PhySimulation`. On entry the session starts the PHY and the Controllers. On exit it stops them. [hci_reset.py](https://github.com/XiaoMi/bsworld/blob/main/components/bscontroller/samples/hci_reset.py) is a complete example. `RadioController(name, public_address='00:00:00:00:00:00', ...)` takes these parameters, all keyword-only after `public_address`.

| Parameter | Use |
| --- | --- |
| `name` | Name used in logs and to select the `controllers` entry of a [configuration](https://github.com/XiaoMi/bsworld/tree/main/components/bscontroller#configuration). |
| `public_address` | Public address in `AA:BB:CC:DD:EE:FF` format. Give each Controller a distinct address. |
| `hci_socket` | Unix-socket path for an external H4 Host. Omit it to exchange H4 packets in-process through `set_packet_sink()` and `on_packet()`. |
| `hci_snoop_file`, `rf_pcap_file`, `ellisys_capture` | Capture outputs. See [HCI and Radio Captures](https://github.com/XiaoMi/bsworld/tree/main/components/bscontroller#hci-and-radio-captures). |
| `config` | A `ControllerConfig`, a configuration mapping, or a JSON file path. `None` selects the built-in defaults. |
| `max_step_us`, `tx_filter` | Positive maximum idle clock step (default 1,000 µs), and an optional `Callable[[bytes], bytes]` that replaces each outgoing PDU before CRC generation, transmission and capture. |

### Bumble Host samples

Follow the [sample setup](https://github.com/XiaoMi/bsworld/tree/main/components/bscontroller/samples#run-a-sample), then run `python -m samples.advertise_scan` from the same directory to start an advertiser and an observer, each on its own Controller. The [sample guide](https://github.com/XiaoMi/bsworld/tree/main/components/bscontroller/samples) also covers GATT, periodic advertising, ISO, and concurrent roles.

### Advanced use

The docstrings describe the lower-level APIs. `RadioController` covers the in-process H4 transport, `start()`, `close()`, `terminated`, and topologies that reserve PHY endpoints themselves. `RadioSession` covers endpoint reservation and Host clock binding (`with_clock`). `ControllerConfig` documents `merged()`, `from_mapping()`, `load()`, `resolve()` and `template()`, and `EllisysCapture` its lifetime. `bscontroller.hci` holds the HCI packet classes, `H4Parser`, `LeFeature` and `LeFeatureMask`. `Radio`, `Phy` and `Received` form the Link Layer's radio interface. `SimulationEventLoop` is the BSClock event loop, described in the [BSClock API Reference](https://github.com/XiaoMi/bsworld/tree/main/components/bsclock#api-reference).

## HCI and radio captures

Run `bscontroller serve` with `--capture-air --log-dir /tmp/bscontroller` to save HCI and radio captures for each Controller and a shared Ellisys trace. From Python, set `hci_snoop_file` and `rf_pcap_file` on each `RadioController`, and pass one `EllisysCapture(path)` as `ellisys_capture` to each Controller whose transmissions belong in the shared trace. Close the `EllisysCapture` after the Controllers stop, for example after leaving `RadioSession`. All capture timestamps use simulation time.

| File from `serve` | Format and contents |
|---|---|
| `hciN.btsnoop` | BTSnoop v1 with H4 datalink type 1002. Records each HCI packet with its length and direction. Open it with [Wireshark](https://www.wireshark.org/) or `btmon -r`. |
| `radioN.pcapng` | PCAPNG with Bluetooth LE Link Layer records and a radio pseudo-header. Holds the Controller's transmissions and the packets the PHY returned while it was receiving, each marked inbound or outbound, with CRC status and, for received packets, RSSI. Open it with Wireshark. |
| `ellisys.bttrp` | Ellisys import trace of the transmissions from all participating Controllers, in simulation timestamp order, with a fixed RSSI. |

Python callers choose their own file names, such as the `<name>.snoop` files of the samples.

```sh
btmon -r /tmp/bscontroller/hci0.btsnoop
wireshark /tmp/bscontroller/radio0.pcapng
```

To open the trace in [Ellisys](https://www.ellisys.com/products/bex400/), select **File > Import**, choose **Bluetooth packets**, then use **Next** and **Browse**.

<p align="center">
  <img src="https://raw.githubusercontent.com/XiaoMi/bsworld/main/components/bscontroller/docs/images/ellisys-trace-import.gif" alt="Import an Ellisys trace" width="760">
</p>

## Configuration

`ControllerConfig` defines Controller parameters and resource limits. Fields you omit retain their defaults.

| JSON key | Default | Range | Spec (Vol 4, Part E) |
|---|---|---|---|
| `hciVersion` | `0x11` (6.3) | `0x06`–`0x11` | 7.4.1 |
| `hciRevision` | `0` | `0`–`0xFFFF` | 7.4.1 |
| `lmpVersion` | `0x11` (6.3) | `0x06`–`0x11` | 7.4.1 |
| `lmpSubversion` | `0` | `0`–`0xFFFF` | 7.4.1 |
| `manufacturer` | `0xFFFF` | `0`–`0xFFFF` | 7.4.1 |
| `aclPacketCount` | `8` | `1`–`255` | 7.8.2 |
| `aclPacketLength` | `251` | `27`–`65535` | 7.8.2 |
| `maxTxOctets` | `251` | `27`–`251` | 7.8.46 |
| `maxTxTime` | `17040` | `328`–`17040` | 7.8.46 |
| `maxRxOctets` | `251` | `27`–`251` | 7.8.46 |
| `maxRxTime` | `17040` | `328`–`17040` | 7.8.46 |
| `advertisingSetCount` | `16` | `1`–`240` | 7.8.58 |
| `maxAdvertisingDataLength` | `1650` | `31`–`1650` | 7.8.57 |
| `filterAcceptListSize` | `16` | `1`–`255` | 7.8.14 |
| `resolvingListSize` | `16` | `1`–`255` | 7.8.41 |
| `periodicAdvertiserListSize` | `8` | `1`–`255` | 7.8.73 |
| `maxConnections` | `64` | `1`–`3839` | 5.3.1 |
| `maxPeriodicSyncs` | `16` | `1`–`3839` | 5.3.1 |
| `isoPacketCount` | `16` | `1`–`255` | 7.8.2 |
| `isoPacketLength` | `251` | `5`–`16383` | 7.8.2 |
| `maxBigs` | `4` | `1`–`240` | 7.8.103, 7.8.106 |
| `maxBis` | `16` | `1`–`3839` | 5.3.1, 7.8.103, 7.8.106 |
| `maxScanDuplicateEntries` | `1024` | `1`–`65535` | Implementation limit |

All ACL connections share the ACL buffers, and all ISO streams share a separate ISO pool. If the Host exceeds the advertised packet length or sends while the corresponding pool is full, the Controller drops that packet and logs the handle and limit.

When scan duplicate filtering is enabled, the limit counts advertising and scan-response records separately. At capacity, a new record evicts the least recently seen entry.

Use `defaults` for settings shared by all Controllers and `controllers` for overrides by Controller name. `serve` names its Controllers `hci0`, `hci1`, and so on.

```json
{
  "defaults": {"aclPacketCount": 16},
  "controllers": {"hci0": {"maxConnections": 2}, "hci1": {"maxTxOctets": 27}}
}
```

Keys accept camelCase and snake_case, and values must be integers. Settings in `defaults` override the built-in values, and `controllers.<name>` overrides the shared settings for that Controller. `ControllerConfig.load()` and `ControllerConfig.from_mapping()` also accept keyword overrides with the highest priority. An unknown key or invalid value logs a warning and keeps the previous value for that key.

Export the built-in defaults to a file, edit it and pass it to `serve`.

```sh
bscontroller config > bsc.json        # every default, ready to edit
bscontroller serve --hci-socket /tmp/radio0.sock /tmp/radio1.sock --config bsc.json
```

From Python, pass the file path, an equivalent mapping or a `ControllerConfig` as `config`, for example `RadioController('hci0', 'F0:F1:F2:F3:F4:01', config='bsc.json')`. A file or mapping applies the `controllers` entry matching the Controller name. Direct construction with snake_case fields, such as `ControllerConfig(max_connections=2)`, raises `ValueError` for an invalid value.

## Supported features

The first table lists the LE FeatureSet bits from [Vol 6, Part B, Table 4.9](https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core_v6.3/out/en/low-energy-controller/link-layer-specification.html#UUID-56ada5ed-4ae3-acee-198f-27ead57d86f1) under their spec names. Rows are grouped by the Core version that introduced the feature, as listed in [Vol 0, Part D, Table 4.2](https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core_v6.3/out/en/consolidated-table-of-contents,-acknowledgments,---core-configurations/core-configurations.html#UUID-8cab5aa9-b6f8-89da-f854-99e472887063). `*` marks a bit that BSController sets in the FeatureSet it reports to the Host. `Host` marks a Host-controlled bit: it is 0 after HCI Reset, and the Host can set it with HCI LE Set Host Feature because the matching Controller feature is supported.

| Core spec version | Bit | Link Layer feature | Supported |
|---|---:|---|:---:|
| 4.0 | 0 | LE Encryption | * |
| 4.1 | 1 | Connection Parameters Request procedure | * |
| 4.1 | 2 | Extended Reject Indication | * |
| 4.1 | 3 | Peripheral-initiated Features Exchange | * |
| 4.1 | 4 | LE Ping | * |
| 4.2 | 5 | LE Data Packet Length Extension | * |
| 4.2 | 6 | LL Privacy | * |
| 4.2 | 7 | Extended Scanning Filter Policies | * |
| 5.0 | 8 | LE 2M PHY | * |
| 5.0 | 9 | Stable Modulation Index - Transmitter |  |
| 5.0 | 10 | Stable Modulation Index - Receiver |  |
| 5.0 | 11 | LE Coded PHY | * |
| 5.0 | 12 | LE Extended Advertising | * |
| 5.0 | 13 | LE Periodic Advertising | * |
| 5.0 | 14 | Channel Selection Algorithm #2 | * |
| 5.0 | 15 | LE Power Class 1 |  |
| 5.0 | 16 | Minimum Number of Used Channels procedure | * |
| 5.1 | 17 | Connection CTE Request |  |
| 5.1 | 18 | Connection CTE Response |  |
| 5.1 | 19 | Connectionless CTE Transmitter |  |
| 5.1 | 20 | Connectionless CTE Receiver |  |
| 5.1 | 21 | Antenna Switching During CTE Transmission (AoD) |  |
| 5.1 | 22 | Antenna Switching During CTE Reception (AoA) |  |
| 5.1 | 23 | Receiving Constant Tone Extensions |  |
| 5.1 | 24 | Periodic Advertising Sync Transfer - Sender | * |
| 5.1 | 25 | Periodic Advertising Sync Transfer - Recipient | * |
| 5.1 | 26 | Sleep Clock Accuracy Updates | * |
| 5.1 | 27 | Remote Public Key Validation | * |
| 5.2 | 28 | Connected Isochronous Stream – Central | * |
| 5.2 | 29 | Connected Isochronous Stream – Peripheral | * |
| 5.2 | 30 | Isochronous Broadcaster | * |
| 5.2 | 31 | Synchronized Receiver | * |
| 5.2 | 32 | Connected Isochronous Stream (Host Support) | Host |
| 5.2 | 33, 34 | LE Power Control Request | * |
| 5.2 | 35 | LE Path Loss Monitoring | * |
| 5.3 | 36 | Periodic Advertising ADI support | * |
| 5.3 | 37 | Connection Subrating | * |
| 5.3 | 38 | Connection Subrating (Host Support) | Host |
| 5.3 | 39 | Channel Classification |  |
| 5.4 | 40 | Advertising Coding Selection | * |
| 5.4 | 41 | Advertising Coding Selection (Host Support) | Host |
| 5.4 | 43 | Periodic Advertising with Responses - Advertiser | * |
| 5.4 | 44 | Periodic Advertising with Responses - Scanner | * |
| 6.0 | 42 | Decision-Based Advertising Filtering | * |
| 6.0 | 45 | Unsegmented Framed Mode |  |
| 6.0 | 46 | Channel Sounding |  |
| 6.0 | 47 | Channel Sounding (Host Support) |  |
| 6.0 | 48 | Channel Sounding Tone Quality Indication |  |
| 6.0 | 63 | LL Extended Feature Set | * |
| 6.0 | 64 | Monitoring Advertisers | * |
| 6.0 | 65 | Frame Space Update | * |
| 6.2 | 66 | UTP OTA mode |  |
| 6.2 | 67 | UTP HCI mode |  |
| 6.2 | 68, 69 | LL_OTA_UTP_IND maximum length |  |
| 6.2 | 72 | Shorter Connection Intervals | * |
| 6.2 | 73 | Shorter Connection Intervals (Host Support) | Host |
| 6.2 | 74 | LE Flushable ACL Data | * |
| 6.3 | 75 | Channel Sounding Enhancement #1 |  |

These features have no FeatureSet bit.

| Core spec version | Feature | Supported |
|---|---|:---:|
| 6.1 | Randomized RPA Updates (HCI LE Set Resolvable Private Address Timeout [v2]) | * |
| 6.2 | Channel Sounding Amplitude-based Attack Resilience |  |
| 6.3 | Channel Sounding Inline PCT Transfer |  |

Each active CIS direction supports a burst number (BN) of 1 and a flush timeout (FT) of one ISO interval. A CIS may use multiple subevents to retransmit that payload. The Controller rejects unsegmented framing (Framing 2) when the Host creates a CIG or BIG and when a peer requests a CIS.

## How it works

The HCI layer exchanges packets with the Host. The Link Layer implements the Controller procedures, and the radio adapter exchanges frames with the PHY through `bs2g4phy`. Protocol behavior follows [Bluetooth Core 6.3](https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core_v6.3/out/en/architecture,-change-history,-and-conventions/architecture.html#UUID-37039e1f-e0cd-37ce-2cf0-15dd6e6cff2e).

<div align="center"><img src="https://raw.githubusercontent.com/XiaoMi/bsworld/main/components/bscontroller/docs/images/radio_controller_arch.svg" alt="Each BSController has an HCI layer, Link Layer and radio adapter on its own BSClock-based event loop. BS2G4PHY connects the workers to a shared BabbleSim PHY." width="80%"><br><em>Figure 1: Controllers on a shared PHY</em></div>

The Link Layer has separate managers for advertising, scanning, initiating connections, synchronization, ACL connections, and isochronous groups. Each ACL connection keeps its own control-procedure state, encryption state and event executor. A single scheduler coordinates radio use across the roles. BSController computes LE channel frequencies, frame bounds, airtime and CRCs. The BabbleSim adapter passes the radio parameters to `bs2g4phy`, which handles FIFO I/O, native receive statuses and the two modem transactions used for LE Coded PHY.

Each `RadioController` owns a worker thread with its own event loop and PHY connection. In socket mode, its `H4Server` opens the Unix socket and frames the byte stream into H4 packets. The worker begins processing Host commands once its radio has synchronized with the PHY. `PhySimulation` allocates device IDs and manages the native PHY and interference processes. `RadioSession` coordinates the Controller workers and reserves a time-only PHY participant when it manages the Host clock.

The PHY grants execution to one participant at a time. BSClock exposes PHY timestamps as asyncio seconds. See [Run a simulation](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#run-a-simulation) for device allocation and grant order, and the BS2G4PHY [Advanced use](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#advanced-use) section for the lower-level PHY APIs.

## Develop from source

Install the package, the local BS2G4PHY and BSClock, and the test tools from `components/bscontroller` in the repository checkout.

```sh
python -m pip install -r requirements-dev.txt
```

Run the unit tests and build the distributions. The [test guide](https://github.com/XiaoMi/bsworld/blob/main/components/bscontroller/tests/README.md) covers the protocol tests and the BabbleSim build they need.

```sh
python -m pytest tests/unit -n auto
python -m build
```

## License

Licensed under the [Apache License 2.0](https://github.com/XiaoMi/bsworld/blob/main/components/bscontroller/LICENSE). Third-party notices are in [NOTICE](https://github.com/XiaoMi/bsworld/blob/main/components/bscontroller/NOTICE).
