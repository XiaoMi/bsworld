# BS2G4PHY

BS2G4PHY lets Python programs participate in a [BabbleSim](https://babblesim.github.io/) 2.4 GHz radio simulation. Use it to prototype a radio adapter, send raw frames from a test peer, or put an existing firmware radio model and a Python device on the same PHY. Each participant has its own device ID and can request a time grant, transmit, or listen for a frame.

## Build the native PHY

Use Linux and Python 3.11 or newer. If you already have a BabbleSim build with the outputs listed below, set `BSIM_OUT_PATH` to its output directory containing `bin/` and `lib/`. Otherwise, on Ubuntu 24.04 x86-64, install the tools for fetching and building BabbleSim.

```sh
sudo apt-get update && sudo apt-get install -y git repo build-essential gcc-multilib g++-multilib gawk python3-venv
```

Fetch the BabbleSim revisions this project tests. They are pinned in [babblesim.xml](https://github.com/XiaoMi/bsworld/blob/main/components/babblesim.xml).

```sh
mkdir -p "$HOME/babblesim" && cd "$HOME/babblesim"
repo init --standalone-manifest --depth=1 -u https://raw.githubusercontent.com/XiaoMi/bsworld/main/components/babblesim.xml
repo sync -c --no-tags
```

Build the PHY, the BLE modem, and the default channel. The table after the commands lists the targets for other features; `PhySimulation` checks for the outputs it needs before it starts the PHY. Without `BSIM_BUILD_FAIL_ASAP=1`, BabbleSim prints a note for a component that fails to build and `make` still exits with status 0.

```sh
export BSIM_COMPONENTS_PATH="$PWD/components"
export BSIM_OUT_PATH="$PWD/build"
export BSIM_BUILD_FAIL_ASAP=1
make -j"$(nproc)" ext_2G4_phy_v1 ext_2G4_modem_BLE_simple ext_2G4_channel_NtNcable
test -x "$BSIM_OUT_PATH/bin/bs_2G4_phy_v1"
```

| Make target | Output under `BSIM_OUT_PATH` | Needed for |
| --- | --- | --- |
| `ext_2G4_phy_v1` | `bin/bs_2G4_phy_v1` | Every simulation |
| `ext_2G4_modem_BLE_simple` | `lib/lib_2G4Modem_BLE_simple.so` | The default `modem='BLE_simple'` |
| `ext_2G4_channel_NtNcable` | `lib/lib_2G4Channel_NtNcable.so` | The default `channel=None` |
| `ext_2G4_channel_multiatt` | `lib/lib_2G4Channel_multiatt.so` | Any `ChannelAttenuation` |
| `ext_2G4_device_burst_interferer` | `bin/bs_device_2G4_burst_interf` | `BurstInterference` |
| `ext_2G4_device_WLAN_actmod` | `bin/bs_device_2G4_WLAN_actmod` | `WlanInterference` |
| `ext_2G4_device_playbackv2` | `bin/bs_device_2G4_playbackv2` | `PlaybackInterference` |

`make -j"$(nproc)" everything` builds all of these and the rest of BabbleSim.

## Install the Python package

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install bs2g4phy
```

## Run the TX/RX sample

The sample starts the PHY, connects two Python devices, sends one frame, and checks that the received bytes match. Download [tx_rx.py](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/samples/tx_rx.py) or use `samples/tx_rx.py` from the source distribution.

```sh
export BSIM_OUT_PATH="$HOME/babblesim/build"
python tx_rx.py
```

```text
RX matched the address at 139 us
TX ended at 180 us
RX frame: 0000555555
PHY log: tx-rx-logs/phy.log
```

## Run a simulation

Import the APIs from `bs2g4phy` unless a section names another module. Arguments ending in `_us` are integer simulation microseconds. `timeout` arguments are wall-clock seconds, with defaults `BSIM_CONNECT_TIMEOUT_SECONDS` (30) for connecting and `BSIM_IO_TIMEOUT_SECONDS` (180) for PHY I/O.

```text
PhySimulation(sim_id, *, log_dir, directory=None, channel=None,
              modem='BLE_simple', dump=False, crc_error_data=False)
```

| Parameter | Use |
| --- | --- |
| `sim_id` | Unique simulation name: a nonempty directory name without path separators. The PHY keeps its FIFOs in `/tmp/bs_<user>/<sim_id>`. |
| `log_dir` | Receives `phy.log`, one `interf_<id>.log` per managed interference source, and `att_matrix.txt` and `timed_att_*.txt` when the channel uses generated paths. A relative path is resolved at construction. |
| `directory` | BabbleSim build directory. `None` uses `BSIM_OUT_PATH`. |
| `channel` | A `ChannelAttenuation`, or `None` for the native `NtNcable` channel. |
| `modem` | Native modem name. Requires `lib/lib_2G4Modem_<modem>.so`. |
| `dump` | Write the native PHY CSV dumps to `results_dir`, which is readable inside the context. |
| `crc_error_data` | Report frames that fail the CRC check with their size. See [Reception](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#reception). |

| Method | Use |
| --- | --- |
| `add_device() -> PhyEndpoint` | Reserve a participant you start and stop. Call `endpoint.connection()` once to get a `PhyConnection`, or pass `sim_id` and `endpoint.dev_id` to an external radio model. To run an asyncio loop on the PHY's time, pass the endpoint to a [BSClock `BabbleSimClock`](https://github.com/XiaoMi/bsworld/tree/main/components/bsclock#run-on-a-babblesim-phy). |
| `add_interference(source) -> int` | Reserve a managed interference process and return its device ID. |
| `configure_channel(channel)` | Set the channel after allocating device IDs and before entering the context. |
| `synchronize()` | Call inside the context after starting your participants. Waits for registration and accepts short-lived interference sources that have already disconnected cleanly. Raises `RuntimeError` if the PHY exits early or a managed source fails during registration. |

Starting and stopping a simulation happens on wall time, so these calls block instead of running on an event loop. Device IDs start at 0 and follow the order of the `add_*` calls. Reserve every participant before entering the context with `with simulation:`. Entering starts the PHY and the managed interference processes. Then connect your participants with `connection.connect()`, from other threads if they connect concurrently, and call `simulation.synchronize()`. Close your participants before exiting the context. See [PHY startup and participant registration](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/docs/msc.md#allocate-devices-and-run-the-phy).

BabbleSim grants one device at a time and waits for its next request. At the same simulation microsecond it orders events by PHY operation priority, then by ascending device ID. Keep the allocation order, random seeds, and timed inputs fixed to replay a simulation. See [how a participant requests a time grant](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/docs/msc.md#wait-for-a-time-grant-or-exchange-a-native-message).

## Transmit and receive frames

Wrap each transaction in `async with connection.request():`. A connection allows one pending request. `request()` and `wait(target_us)` are described in the `PhyConnection` docstrings. By default a connection awaits its FIFO on a wall-clock event loop; `endpoint.connection(blocking=True)` blocks the calling thread instead. A nonblocking connection refuses requests on a loop whose `uses_simulation_time` is true, because that loop would advance its own clock while the request awaits the FIFO.

```text
await connection.transmit_frame(packet, *, start_us, end_us, address, modulation,
                                frequency_mhz, power_dbm, coding=None) -> int
await connection.receive_frame(*, start_us, until_us, deadline_us, address, modulation,
                               frequency_mhz, sync_us, header_us, bitrate,
                               packet_size, on_address) -> Reception
```

| Parameter | Use |
| --- | --- |
| `start_us`, `end_us` | Absolute start and exclusive end of a transmission. TX returns the last occupied PHY tick, typically `end_us - 1`. |
| `until_us`, `deadline_us` | End of the RX search window and hard receive deadline. `until_us - start_us` must fit in 32 bits. Use `NEVER` (`2**64 - 1`) for no deadline. |
| `address`, `modulation` | Synchronization address, such as the BLE access address, and `Modulation.LE_1M`, `LE_2M`, `LE_CODED`, or another native modem identifier. |
| `frequency_mhz`, `power_dbm` | Carrier frequency in MHz and TX power in dBm. |
| `sync_us`, `header_us`, `bitrate` | Receiver sync and header durations, and the bit rate in bits per second. |
| `packet`, `coding` | Frame bytes, including any CRC bytes the modem expects. `coding=None` sends a v1 TX command; an integer sends a v2 command with that coding factor. |
| `packet_size`, `on_address` | Inclusive `(minimum, maximum)` frame size in bytes, and a synchronous callback called when the address matches with the `RX_ADDRESS` response's `end_time` (`address_end_us`), distinct from `Reception.address_us` and the final `Reception.last_us`. |

### Reception

`receive_frame()` and `receive_frame_v2()` return a `Reception` with `packet` (bytes), `size` (reported length), `status` (an `RxStatus` value for known PHY status codes: `OK`, `CRC_ERROR`, `HEADER_ERROR`, `NO_SYNC`, or `IN_PROGRESS`, or the raw `int` if unknown), `address_us` (start of address acquisition), `last_us` (last PHY tick of the response), and `rssi_dbm`. `has_frame` is true when `size` is nonzero and the status is `OK` or `CRC_ERROR`. `crc_ok` is true for `OK`. Use `packet` only when `has_frame` is true. The bytes are read as soon as the address is acquired, so `packet` can be nonempty after a failed reception. A CRC-error frame reports a nonzero `size` only with `crc_error_data=True`; otherwise the PHY reports size 0. A frame outside `packet_size` returns `IN_PROGRESS` with an empty `packet` and leaves the connection ready. See [TX and RX requests on the native connection](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/docs/msc.md#send-and-receive-a-radio-frame).

### LE Coded helpers

`transmit_coded()` and `receive_coded()` in `bs2g4phy.ble` run the BLE modem's two LE Coded transactions, the S=8 coding indicator and then the frame at S=2 or S=8, inside one `connection.request()` block. A `coding` other than 2 or 8 raises `ValueError`. `receive_coded()` returns `(reception, coding)`, or `None` when the coding indicator is not received, its segment ends at or after `deadline_us`, or the frame is missing, truncated, or outside `packet_size`. With `crc_error_data=True` it can return a frame that failed the CRC check, so check `reception.crc_ok`.

## Configure path attenuation and interference

Configure the channel and register interference sources before entering the context. Import the sources from `bs2g4phy.interference` and pass each one to `simulation.add_interference(source)`. Its process starts when the context opens. Each attenuation override applies to one directed path from `tx` to `rx`, using IDs from `PhyEndpoint.dev_id` or `add_interference()`. The reverse path uses its own override or the channel default. See [when attenuation and interference take effect](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/docs/msc.md#configure-attenuation-and-interference).

| `ChannelAttenuation` parameter | Default | Meaning |
| --- | --- | --- |
| `default_attenuation_db` | `60.0` | Loss for paths without an override. `-100.0` to `100.0` dB. |
| `extra_attenuation_db` | `0.0` | Additional attenuation on every path. `-100.0` to `100.0` dB. |
| `matrix_file` | `None` | Path to a `multiatt` matrix file. Use either this file or generated paths. |
| `static_paths` | `[]` | `StaticAttenuation(tx, rx, attenuation_db)` values with one finite value in dB each. |
| `timed_paths` | `[]` | `TimedAttenuation(tx, rx, times_us, attenuation_db)` values. Supply at least two strictly increasing, nonnegative timestamps and one finite dB value per timestamp. The PHY interpolates linearly between points. |

```text
BurstInterference(center_freq_mhz, power_dbm=20.0, interf_type='CW', windows=[], rand_seed=None)
WlanInterference(channel=None, center_freq_mhz=None, power_dbm=20.0,
                 config_set='5', mod_type='WLAN', windows=[], rand_seed=None)
PlaybackInterference(input_file, tx=True, rx=True, rssi=True, cca=True)
```

| Parameter | Accepted values |
| --- | --- |
| `center_freq_mhz` | Strictly between `2273.0` and `2527.0` MHz. BLE primary advertising uses 2402, 2426, and 2480 MHz. |
| `power_dbm` | `-128.0` to `127.0` dBm, inclusive. |
| `windows` | Up to 256 `(start_us, end_us)` integer pairs with `0 < start_us < end_us`. Each start must be strictly after the previous end. An empty list runs the source for the whole simulation. |
| `rand_seed` | Unsigned 32-bit integer, or `None` for the native default. |
| `interf_type`, `mod_type` | `CW`, `WLAN`, `BLE`, `WN1`, `WN2`, `WN4`, `WN8`, `WN16`, `WN20`, `WN40`, `WN80`. |
| `channel` (WLAN) | 1 to 14. Channel 14 maps to 2484 MHz. Specify exactly one of `channel` and `center_freq_mhz`. |
| `config_set` (WLAN) | `VoIP`, `VideoConf`, `FileDownload`, `100`, `50`, `25`, `10`, or `5`. `FileDownload`, `100`, `50`, `25`, and `10` also accept the suffixes `_24M`, `_12M`, and `_6M`. |
| `input_file` (playback) | File prefix without an extension, such as `Path('recordings/run')`. |
| `tx`, `rx`, `rssi`, `cca` (playback) | Replay the matching `.Txv2.csv`, `.Rxv2.csv`, `.RSSI.csv`, and `.CCA.csv` files. |

## Troubleshooting

- `ValueError: BabbleSim build outputs are missing: ...` or `BabbleSim PHY executable missing`: build the listed targets from the [build table](https://github.com/XiaoMi/bsworld/tree/main/components/bs2g4phy#build-the-native-phy) or point `BSIM_OUT_PATH` at the right build.
- `FileExistsError` for `/tmp/bs_<user>/<sim_id>`: an earlier run left its state directory. Check that no PHY still uses it, then remove it, or use a new `sim_id`.
- `TimeoutError: timed out waiting for device registration` from `synchronize()` after 30 s: a reserved participant never connected.
- `RuntimeError: PHY exited with status ...` at context exit: a participant was still open, or the PHY failed. Close every participant before exiting and read `phy.log`.

## Advanced use

To launch the PHY yourself or drive requests from your own scheduler, see the docstrings of `PhyConnection`, `PhyProcess`, and `phy_command()`. Follow [direct PHY process ownership](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/docs/msc.md#own-the-native-process-directly) and [the callback at a radio pause](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/docs/msc.md#pause-a-radio-operation-and-reevaluate).

## Develop from source

Install the package and its test tools from `components/bs2g4phy` in the repository checkout.

```sh
python -m pip install -e '.[test]'
```

Run the tests and build the distributions.

```sh
python -m pytest
python -m build
```

The tests in `tests/integration` exchange frames, time grants and abort reevaluations with a real PHY. They skip unless `BSIM_OUT_PATH` points to a build with the `ext_2G4_phy_v1`, `ext_2G4_modem_BLE_simple`, `ext_2G4_channel_NtNcable` and `ext_2G4_channel_multiatt` outputs; the interference case also needs `ext_2G4_device_burst_interferer`.

## License

Licensed under the [Apache License 2.0](https://github.com/XiaoMi/bsworld/blob/main/components/bs2g4phy/LICENSE).
