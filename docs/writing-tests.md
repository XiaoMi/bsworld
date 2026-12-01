# Writing tests

English | [简体中文](zh-CN/writing-tests.md)

A BSWorld test is an async pytest test. It builds a topology with one Controller per Bluetooth Host on a shared simulated radio, optionally adds interference and path attenuation, then drives the Hosts and checks what they report. A Host is either Bumble in the test process or a Host stack in a UML Guest. This guide covers each of these parts and how simulation time affects waits and timeouts.

## Test lifecycle

The `topo` fixture gives each test its own `BluetoothTopology`.

1. Add Controllers, interference sources and channel attenuation.
2. `await topo.start()` starts the PHY, the Controllers and the interference sources, and moves the event loop to simulation time. The topology cannot be changed after this.
3. Connect the Hosts: [Bumble](#bumble-hosts) through `controller.hci_sock`, a UML Guest through [`UmlGuest`](#uml-guests).
4. At teardown, the fixture stops the Guests, the Controllers and the PHY.

Each test has its own simulation ID, socket directory and [log directory](artifacts.md), so tests can run in parallel with `pytest -n auto`.

## Controllers

Add one Controller per Host.

```python
from bscontroller import ControllerConfig

controller = topo.add_controller(
    public_address="F0:F1:F2:F3:F4:01",
    config=ControllerConfig(max_connections=1),
)
```

| Argument | Meaning |
|---|---|
| `public_address` | `AA:BB:CC:DD:EE:FF`. Defaults to `F0:F1:F2` followed by the 24-bit PHY device ID. Controllers get device IDs 0, 1, 2 and so on in the order they are added. |
| `config` | Controller parameters such as buffer sizes and list sizes. See [BSController configuration](../components/bscontroller/README.md#configuration). |
| `log_subdir` | Capture directory relative to the test log directory. Defaults to `controllers/hci<N>`. |
| `max_step_us` | Longest idle step of this Controller's clock, in microseconds. |

## Bumble Hosts

A Bumble Host runs in the test's event loop and opens its Controller's H4 socket. Close the transport before the test returns.

```python
from bumble.device import Device
from bumble.transport import open_transport

controller = topo.add_controller()
await topo.start()

async with await open_transport(f"unix:{controller.hci_sock}") as transport:
    device = Device.with_hci(
        "scanner", "F0:F1:F2:00:00:01", transport.source, transport.sink
    )
    await device.power_on()
    await device.start_scanning()
```

[bumble_peer.py](../tests/integration/uml/bumble_peer.py) has helpers for advertising, scanning and connecting that the UML suites use.

## Simulation time

Until `topo.start()` returns, the event loop runs on wall-clock time. After that, `loop.time()`, `asyncio.sleep()`, `asyncio.wait_for()` and `asyncio.timeout()` count simulation time.

```python
await topo.start()
await asyncio.sleep(0.2)  # 200 ms of simulation time
```

The diagram shows one step of the clock shared by the test and the radio participants. [BSClock](../components/bsclock/README.md#simulationeventloop) describes how the loop chooses its steps.

<div align="center"><img src="images/bluetooth-diagram.svg" alt="One BSWorld discrete-time step" width="80%"></div>

> [!WARNING]
> Keep blocking and threaded work out of the test after `topo.start()`. A blocking call such as `time.sleep()` stops the event loop and every participant with it. Work in `asyncio.to_thread()` lets the loop run on, so the simulation time it takes depends on host speed and the run no longer repeats.

## UML Guests

`UmlGuest` boots a UML kernel whose Virtio Bluetooth device is connected to one Controller. The Guest sees it as `hci0`. Open the Guest after `topo.start()` with `with`, not `async with`. Starting and stopping block the event loop, and simulation time does not advance meanwhile.

```python
import os
from pathlib import Path

from bsworld.uml import UmlGuest

# Put the Controller captures beside the Guest console log.
controller = topo.add_controller(log_subdir="uml/host")
await topo.start()

with UmlGuest(
    topo,
    controller,
    kernel=Path(os.environ["BSWORLD_UML_KERNEL"]),
    rootfs=Path(os.environ["BSWORLD_UML_ROOTFS"]),
    init="/init",
    label="host",
) as guest:
    await guest.wait_log(r"^BSWORLD_UML_READY$")
```

| Argument | Meaning |
|---|---|
| `kernel` | UML kernel built as described in [UML Host tests](../tests/integration/uml/README.md). |
| `rootfs` | Guest root directory, mounted read-only. Defaults to `/` of the host machine. |
| `init` | Absolute path of the init program inside `rootfs`. The test root filesystem's `/init` prints `BSWORLD_UML_READY` and starts a shell on the console. |
| `label` | Name of the Guest, unique within the topology. |
| `log_subdir` | Directory of the console log `<label>.log`. Defaults to `uml/<label>`. |

For several Guests, give each one its own label and Controller.

### Console output

`guest.wait_log(pattern, timeout=30.0)` waits for a console line.

- It applies `re.search()` to each complete line in arrival order.
- Every line it reads is consumed, including the match. The next call sees only later lines, so write successive waits in the order the lines are expected.
- It returns the matching line without trailing whitespace.
- The timeout counts simulation seconds and raises `TimeoutError`. If the Guest exits first, `wait_log()` raises that failure instead.

### Shell commands

`guest.shell.run(line)` writes one line to the Guest console, and `guest.shell.run_many(lines)` writes several in order. Confirm the effect with `wait_log()`.

```python
await guest.shell.run('echo "BSWORLD_$((6 * 7))"')
# The console echoes the command line too, so match only the shell's output.
await guest.wait_log(r"BSWORLD_42", timeout=5)
```

The commands for each Host and the lines they wait for are in the suite tests, for example [zephyr/shell.py](../tests/integration/uml/zephyr/shell.py), [bluez/test_uml_bluez.py](../tests/integration/uml/bluez/test_uml_bluez.py) and [nuttx/test_btsak.py](../tests/integration/uml/nuttx/test_btsak.py).

## Radio conditions

Add interference sources and set attenuation before `topo.start()`. This example runs a burst interferer from 1 s to 2 s of simulation time and attenuates it by 80 dB toward the scanner. Other paths use 60 dB.

```python
from bsworld.interference import StaticAttenuation

scanner = topo.add_controller()
jammer = topo.add_burst_interference(
    center_freq_mhz=2402.0,
    power_dbm=10.0,
    windows=[(1_000_000, 2_000_000)],
)
topo.set_channel_attenuation(
    default_db=60.0,
    static_paths=[StaticAttenuation(tx=jammer, rx=scanner, attenuation_db=80.0)],
)
```

- `windows` lists `(start_us, end_us)` pairs. Without it, the source is active for the whole run.
- A path endpoint is a Controller, an interference source or a PHY device ID. Each path has one direction, from `tx` to `rx`.
- `timed_paths` takes `TimedAttenuation` values for attenuation that changes over time. `extra_db` adds loss to every path, and `matrix_file` passes a native attenuation matrix instead.
- `topo.add_wlan_interference()` models WLAN traffic, and `topo.add_playback_interference()` replays a recording.

Value ranges and file formats are in [BS2G4PHY](../components/bs2g4phy/README.md#configure-path-attenuation-and-interference).

## Examples

- [BlueZ](../tests/integration/uml/bluez/test_uml_bluez.py): two Guests advertise to one Bumble observer.
- [NuttX BTSak](../tests/integration/uml/nuttx/test_btsak.py): directional interference blocks one of two scanners until the interference ends.
- [BabbleSim captures](../tests/integration/babblesim/test_hci_snoop.py): raw H4 traffic without a Host stack.
