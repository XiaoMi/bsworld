# BSUML

BSUML runs User Mode Linux (UML) guests on simulation time from a Python asyncio program. UML's `time-travel=ext` mode hands the guest kernel's clock to an external calendar, so the guest runs only when the simulation lets it. BSUML implements that calendar and a vhost-user backend for the guest's Virtio devices. Your code supplies the devices, which connect the guest to the rest of the simulation, and decides when each guest runs and how far it may run on its own. BSUML does not start the kernel, build a root filesystem, or schedule guests.

BSUML has two public modules, and neither imports the other. Use the calendar alone for a guest without devices, or the backend with any devices you write.

| Module | Contents |
| --- | --- |
| `bsuml.timetravel` | `TimeTravelCalendar`, the `GuestDevices` protocol and `UML_TIMEOUT` |
| `bsuml.vhost` | `VhostUserBackend` and `VhostBuffer`, speaking the vhost-user dialect of UML's `virtio_uml` driver: two queues per device, one shared memory region, and in-band notifications, so the calendar controls when each interrupt arrives |

## Install the Python package

Use Linux and Python 3.11 or newer. The guest kernel needs `CONFIG_UML_TIME_TRAVEL_SUPPORT`, and `CONFIG_VIRTIO_UML` for vhost-user devices.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install bsuml
```

## Run the sample

[samples/README.md](https://github.com/XiaoMi/bsworld/blob/main/components/bsuml/samples/README.md) sets up a UML kernel and runs a guest with a Virtio console. The sample types `date`, `sleep 5` and `echo` into the guest's shell, and the 5 seconds of simulation time pass at once.

## Run a guest

A guest needs a calendar and, optionally, devices. The calendar listens on a Unix socket, and the kernel connects to it when it boots. The sample follows these steps with one Virtio console. See [the exchange through the first WAIT](https://github.com/XiaoMi/bsworld/blob/main/components/bsuml/docs/msc.md#start-the-calendar).

1. Create a `bsuml.timetravel.TimeTravelCalendar` on a socket path and call `listen()`.
2. Start a `bsuml.vhost.VhostUserBackend` for each Virtio device and call `listen()` on it.
3. Start the kernel with `time-travel=ext:<calendar socket>` and `virtio_uml.device=<backend socket>:<Virtio device ID>` for each device.
4. Call `calendar.connect(loop, now_ns=..., alive=..., devices=..., on_ready=...)`. `now_ns()` returns the current simulation time. It blocks until the guest first waits for simulation time.
5. When the guest is done, stop the kernel, then close the calendar. UML panics when the calendar socket closes while it runs.

## Write the devices

`devices` implements the `GuestDevices` protocol. It wraps your backends and whatever they connect to, such as a socket or a log. While the guest runs, the event loop is blocked, so the calendar services the devices itself: a guest can block on a device until its host side answers. See [Virtqueue buffers and completion](https://github.com/XiaoMi/bsworld/blob/main/components/bsuml/docs/msc.md#move-buffers-through-a-queue).

| Member | Use |
| --- | --- |
| `transport_read_fds` | Descriptors to service while the guest runs: only those the guest may block on, such as the backends' sockets. Input from outside, such as a peer's socket, belongs in `read_fds` only, so it reaches the guest when it next waits. |
| `read_fds`, `write_fds` | Descriptors the calendar watches in the event loop while the guest waits. |
| `notification_fds` | Descriptors to service while waiting for the guest to acknowledge interrupts. |
| `service(readable, writable)` | Handle ready transport and output from the guest. |
| `has_input` | The device has data queued for the guest. |
| `deliver_input()` | Publish queued input to the waiting guest, for example by filling its receive buffers. |
| `has_notifications` | A device completed a request and needs to interrupt the guest. |
| `flush_notifications()` | Send those interrupts. The calendar calls it when the guest can take them. |
| `notifications_pending` | The guest has not acknowledged the interrupt requests yet. |

A `VhostUserBackend` provides the parts for one device, including `read_fds`, `write_fds`, `notification_fd` and `service(readable, writable)`, which returns the queues the guest kicked. Use `pop(queue)` and `complete(queue, buffer, length)` for the guest's requests, and `has_notifications`, `notifications_pending` and `flush_notifications()` for interrupts.

## Schedule the guest

The calendar never runs the guest on its own: your code decides when it runs, whether guests run one at a time, and how far each one may run without reporting its events. See [Holding a guest at UPDATE](https://github.com/XiaoMi/bsworld/blob/main/components/bsuml/docs/msc.md#grant-a-turn-and-hold-at-update).

| Member | Use |
| --- | --- |
| `request_ns` | The time the guest asked to run, or `None`. |
| `next_ns` | The earliest time the guest needs a turn, including device interrupts, or `None`. |
| `resume(free_until_ns, deadline)` | Run the guest at `request_ns` until it waits again, and return `None`, or until it reports its time, and return that time. |
| `proceed(free_until_ns, deadline)` | Let the guest go on from the time it reported, with a new FREE_UNTIL. It returns like `resume()`. |
| `service_guest_output()` | Service ready transport and output from the waiting guest without blocking. |
| `deliver_guest_input(deadline)` | Publish input to the waiting guest, settle due interrupts and rearm device watches. |
| `has_guest_input` | The guest is waiting and a device has input queued for it. |
| `devices_changed()` | Notify `on_ready` of newly queued input when the guest is waiting. |
| `close()` | Disconnect the guest. Afterwards it is never due; a `TimeTravelCalendar` is single-use, so create a new instance for another guest session. |

`on_ready` reports device work. Call `service_guest_output()` while the guest waits, then let handlers process that output. Call `deliver_guest_input()` to publish any input they queued and rearm device watches. While the calendar waits for interrupt acknowledgments, it services the notification descriptors and answers time-travel messages on the clock socket. Use the resulting `request_ns` to decide whether to `resume()` the guest at the current time. Use `next_ns` to schedule guest requests and interrupts due later.

Check `has_guest_input` when the guest first waits to find input queued while it was running or held at an UPDATE. The device may need to keep some data queued until the guest offers receive buffers. Device readiness or the guest's next request can trigger another delivery attempt. See [Input delivery and interrupts during WAIT](https://github.com/XiaoMi/bsworld/blob/main/components/bsuml/docs/msc.md#service-a-waiting-guest).

`free_until_ns` becomes the guest's FREE_UNTIL. The guest handles its own events before that time without reporting them, so pick the earliest time another participant may need to act. The calendar injects later interrupts no earlier than that time, so guest time never moves back. `deadline` is a `time.monotonic()` limit for the clock or interrupt exchanges. The event loop blocks during those exchanges, so simulation time stands still.

The guest reports its time with UPDATE before it notifies a device, so the world can see what it does then. The calendar holds the guest there and `resume()` returns that time. Let simulation time reach it, then call `proceed()`, usually with a FREE_UNTIL that ends sooner, since the world may now answer the guest. The guest's devices are not serviced while it is held.

## API

| Name | Use |
| --- | --- |
| `bsuml.timetravel.TimeTravelCalendar(path, *, on_failure=None, wall_clock_start=...)` | The calendar side of the time-travel protocol for one guest. `wall_clock_start` is the guest's datetime at simulation time zero, with a UTC offset. It defaults to `1970-01-01T00:00:00Z`, the Unix epoch. `on_failure` receives the error when the guest fails after boot. |
| `bsuml.timetravel.GuestDevices` | The protocol described above. |
| `bsuml.timetravel.UML_TIMEOUT` | Wall-clock seconds a guest may take to connect or yield, 60 by default. |
| `bsuml.vhost.VhostUserBackend(path, *, config=None)` | A vhost-user device backend with split virtqueues. `config` is the device's configuration space. |
| `bsuml.vhost.VhostBuffer` | A popped virtqueue descriptor chain with `read()`, `write()` and `capacity`. |

## Develop from source

Install the package and its test tools from `components/bsuml` in the repository checkout.

```sh
python -m pip install -e '.[test]'
```

Run the tests and build the distributions. The tests play the guest's side of the sockets and need no kernel.

```sh
python -m pytest
python -m build
```

## License

Licensed under the [Apache License 2.0](https://github.com/XiaoMi/bsworld/blob/main/components/bsuml/LICENSE).
