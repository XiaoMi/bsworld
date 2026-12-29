# Writing tests

English | [简体中文](zh-CN/writing-tests.md)

A BSWorld test is an async pytest test. It builds a topology with one Controller per Bluetooth Host on a shared simulated radio, optionally adds interference and path attenuation, then drives the Hosts in simulation time and checks what they report. A Bumble Host runs in its Controller's thread. A UML Host runs in a guest process and connects to the Controller through Virtio Bluetooth.

## Test lifecycle

The `topo` fixture gives each test its own `BluetoothTopology`. Add Controllers and any interference or attenuation, then call `await topo.run(main)`. It freezes the scenario, opens the radio session, runs `main()` on simulation time and closes the session before returning. [Topology lifecycle](msc/bsworld.md#topology-lifecycle)

Open and drive [Bumble Hosts](#bumble-hosts) or [UML Guests](#uml-guests) inside `main()`. A topology runs once. The fixture waits for any remaining simulation work and cleans up test resources at teardown.

```python
async def test_scan(topo):
    controller = topo.add_controller()

    async def main():
        ...  # Open and drive the Hosts here.

    await topo.run(main)
```

Open the Hosts inside `main()`, and pass results out as plain values. `main()` reaches a Host only through messages to its Controller's thread; see [Simulation time](#simulation-time) for when they arrive.

If you instantiate `BluetoothTopology` directly outside the `topo` fixture, wrap `run()` so cancellation still waits for teardown and releases process-level log, signal, and active-topology ownership:

```python
try:
    await topo.run(main)
finally:
    await topo.stop()
```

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
| `inbox_poll_us` | How often this Controller reads messages from `main()`, in microseconds of simulation time: at each multiple of it. Messages wait at most this long, and no wait of the Controller for the PHY lasts longer. Defaults to 100,000 µs. |

## Bumble Hosts

`open_bumble_host(stack, controller, name)` powers on a Bumble `Device` in the Controller's thread, as its Host, and returns a `BumbleHost` for `main()`. The Device uses the Controller's address bytes as its Bumble address unless you pass `address`, and powers off when `stack` closes. Pass the Device a Bumble `DeviceConfiguration` with `config`. See [Bumble Host attachment and shutdown](msc/bsworld.md#bumble-host-attachment).

`main()` sends functions to run on the Device in the Controller's thread. The [cross-thread call sequence](msc/bsworld.md#controller-calls-and-messages) shows when those functions start and how messages and results return.

- `await host.call(function, *args)` runs `function(device, *args)` and returns its result.
- `host.submit(function, *args)` runs `function(channel, device, *args)` and returns a `RemoteTask` at once. The coroutine and `main()` exchange messages with `channel.send()` and `task.receive()`, and with `task.send()` and `channel.receive()`. `await task` returns the coroutine's result or raises its exception; cancelling the task cancels the coroutine.

Return plain values. A Bumble object that comes back may only be passed to later calls.

```python
import asyncio
from contextlib import AsyncExitStack

from bsworld.bumble import open_bumble_host

advertiser_controller = topo.add_controller()
scanner_controller = topo.add_controller()


async def first_advertiser(channel, device):
    """Runs in the Controller's thread: scan until a device advertises."""
    found = asyncio.get_running_loop().create_future()

    def on_advertisement(advertisement):
        if not found.done():
            found.set_result(advertisement)

    device.on("advertisement", on_advertisement)
    await device.start_scanning()
    try:
        channel.send("scanning")
        advertisement = await found
        return advertisement.address.to_string(with_type_qualifier=False)
    finally:
        device.remove_listener("advertisement", on_advertisement)
        await device.stop_scanning()


async def main():
    async with AsyncExitStack() as stack:
        advertiser = await open_bumble_host(stack, advertiser_controller, "advertiser")
        await advertiser.call(lambda device: device.start_advertising())
        stack.push_async_callback(advertiser.call, lambda device: device.stop_advertising())
        scanner = await open_bumble_host(stack, scanner_controller, "scanner")
        task = scanner.submit(first_advertiser)
        assert await task.receive() == "scanning"
        return await asyncio.wait_for(task, timeout=10)

address = await topo.run(main)
```

[bumble_peer.py](../tests/integration/uml/bumble_peer.py) has helpers for advertising and scanning that the UML suites use.

## Simulation time

Inside `main()` and in the Hosts, `loop.time()`, `asyncio.sleep()`, `asyncio.wait_for()` and `asyncio.timeout()` count simulation time. The test function's own loop stays on wall-clock time.

```python
async def main():
    await asyncio.sleep(0.2)  # 200 ms of simulation time

await topo.run(main)
```

Follow [how the test clock obtains a PHY grant](msc/bsworld.md#test-clock-advances-to-a-timer) and [how the PHY pauses radio work for a timer](msc/bsworld.md#controller-radio-yields-at-timer-deadlines).

`main()` and each Controller run in their own threads, each on its own participant of the PHY. A message between threads takes effect when the receiver next reads its messages: after at most 100 ms of simulation time by default, and at the same simulation time in every run. So do not expect a Host to act at once on a message from `main()`. Wait for its reply, or let the Host wait, for example in a coroutine passed to `submit()`. A Host's own timers run on time, also during a long radio transaction: the PHY pauses the transaction at the Host's next timer.

> [!WARNING]
> Keep blocking and threaded work out of `main()` and out of the functions you send to a Host. A blocking call such as `time.sleep()` stops its loop and every participant with it. Work in `asyncio.to_thread()` lets the loop run on, so the simulation time it takes depends on host speed and the run no longer repeats.

## UML Guests

`UmlGuest` boots a UML kernel whose Virtio Bluetooth device connects the Guest's Host stack to its Controller. The Guest sees the device as `hci0`. The Controller thread runs the time-travel scheduler and Virtio backends. Open the Guest inside `main()` with `async with`, so it stops before `main()` returns. Starting and stopping block the Controller's loop on purpose, and simulation time does not advance meanwhile. See [Guest startup and console I/O](msc/bsworld.md#uml-guest-lifecycle-and-console).

```python
import os
from pathlib import Path

from bsworld.uml import UmlGuest

# Put the Controller captures beside the Guest console log.
controller = topo.add_controller(log_subdir="uml/host")

async def main():
    async with UmlGuest(
        topo,
        controller,
        kernel=Path(os.environ["BSWORLD_UML_KERNEL"]),
        rootfs=Path(os.environ["BSWORLD_UML_ROOTFS"]),
        init="/init",
        label="host",
    ) as guest:
        await guest.wait_log(r"^BSWORLD_UML_READY$")

await topo.run(main)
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
- The timeout counts simulation seconds on the Guest's clock and raises `TimeoutError`. If the Guest exits first, `wait_log()` raises that failure instead.

### Shell commands

`guest.shell.run(line)` writes one line to the Guest console, and `guest.shell.run_many(lines)` writes several in order. Both return at once: the Guest receives the lines when its Controller's thread next runs. A failure to write them is raised by the next `wait_log()`, or when the `async with` block ends. Confirm the effect with `wait_log()`.

```python
await guest.shell.run('echo "BSWORLD_$((6 * 7))"')
# The console echoes the command line too, so match only the shell's output.
await guest.wait_log(r"BSWORLD_42", timeout=5)
```

The commands for each Host and the lines they wait for are in the suite tests, for example [zephyr/shell.py](../tests/integration/uml/zephyr/shell.py), [bluez/test_uml_bluez.py](../tests/integration/uml/bluez/test_uml_bluez.py) and [nuttx/test_btsak.py](../tests/integration/uml/nuttx/test_btsak.py).

## Radio conditions

Add interference sources and set attenuation before `topo.run(main)`. This example runs a burst interferer from 1 s to 2 s of simulation time and attenuates it by 80 dB toward the scanner. Other paths use 60 dB. See [Mapping attenuation and interference to PHY endpoints](msc/bsworld.md#radio-conditions-and-endpoint-mapping).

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
- A path endpoint is a Controller, an interference source or an integer PHY device ID. Prefer passing the Controller or interference reference directly; if you use integer IDs, `N` Controllers take `0..N-1`, `RadioSession` reserves `N` for the simulation clock, and interference sources follow from `N+1` in registration order. Each path has one direction, from `tx` to `rx`.
- `timed_paths` takes `TimedAttenuation` values for attenuation that changes over time. `extra_db` adds loss to every path, and `matrix_file` passes a native attenuation matrix instead.
- `topo.add_wlan_interference()` models WLAN traffic, and `topo.add_playback_interference()` replays a recording.

Value ranges and file formats are in [BS2G4PHY](../components/bs2g4phy/README.md#configure-path-attenuation-and-interference).

## Examples

- [BlueZ](../tests/integration/uml/bluez/test_uml_bluez.py): two Guests advertise to one Bumble observer.
- [NuttX BTSak](../tests/integration/uml/nuttx/test_btsak.py): directional interference blocks one of two scanners until the interference ends.
