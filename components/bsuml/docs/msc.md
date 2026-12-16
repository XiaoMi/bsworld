# BSUML sequence diagrams

[BSUML guide](../README.md)

`TimeTravelCalendar` handles the guest's clock socket. The caller owns the kernel process and supplies simulation time through a `now_ns` callback. It also decides when to run the guest and when to deliver device input. `GuestDevices` describes the device hooks the calendar calls. `VhostUserBackend` implements the socket and shared queues for one Virtio device. The caller can implement `GuestDevices` with one or more backends. [Calendar source](../src/bsuml/timetravel.py) · [Vhost-user source](../src/bsuml/vhost.py) · [Console sample](../samples/virtio_console_shell.py)

## Start the calendar

The caller opens the listeners and starts the kernel with `time-travel=ext:<calendar path>` and, for each Virtio device, `virtio_uml.device=<backend path>:<device ID>`. `connect()` samples the caller's simulation time and blocks until the first `WAIT`. The calendar services the device transport during that exchange so the kernel can complete device operations while it boots.

```mermaid
sequenceDiagram
    participant App as Caller
    participant Cal as TimeTravelCalendar
    participant Kernel as UML kernel
    App->>Cal: TimeTravelCalendar(path, wall_clock_start=...)
    App->>Cal: listen()
    App->>Kernel: Launch with the calendar socket path
    App->>Cal: connect(loop, now_ns=..., ...)
    Cal->>App: now_ns()
    App-->>Cal: Current simulation time in ns
    Kernel->>Cal: Connect and START
    Cal-->>Kernel: ACK with descriptors selecting socket mode
    opt Kernel queries time of day
        Kernel->>Cal: GET_TOD
        Cal-->>Kernel: ACK with wall_clock_start_ns + guest_ns
    end
    opt Kernel changes its requested time
        Kernel->>Cal: REQUEST(request_ns)
        Cal-->>Kernel: ACK
    end
    Kernel->>Cal: WAIT
    Cal-->>Kernel: ACK
    Cal->>Cal: Arm readiness watches
    Cal-->>App: Return at the first wait
```

`GET` returns the calendar's current guest time in nanoseconds. `GET_TOD` adds that time to the configured epoch and returns Unix nanoseconds. The constructor defaults to `1970-01-01T00:00:00Z` and requires a UTC offset and a value representable as nonnegative signed 64-bit Unix nanoseconds. `UML_TIMEOUT` defaults to 60 wall-clock seconds for connection and the first yield. Before the connection arrives, `alive()` allows a guest that exited to fail the attempt early. [Boot and time-of-day tests](../tests/timetravel_test.py)

<details>
<summary>Interfaces in this flow</summary>

- `bsuml.timetravel.TimeTravelCalendar`, `TimeTravelCalendar.path`
- `TimeTravelCalendar.listen`, `TimeTravelCalendar.connect`, `bsuml.timetravel.UML_TIMEOUT`
- `loop`, `now_ns`, `alive`, `devices`, `wall_clock_start`

</details>

## Grant a turn and hold at UPDATE

Once a request is due, the caller chooses a free-run limit and calls `resume()`. The calendar sends `FREE_UNTIL` and `RUN(request_ns)`, raising the limit to the requested time if needed. The guest can schedule local events strictly before its limit. `deadline` is an absolute `time.monotonic()` deadline used for the blocking exchanges. The caller's asyncio loop does not run during those calls. While the guest runs, the calendar polls its clock socket and services `GuestDevices.transport_read_fds` and `GuestDevices.write_fds` through `GuestDevices.service()`.

```mermaid
sequenceDiagram
    participant App as Caller
    participant Cal as TimeTravelCalendar
    participant Kernel as UML kernel
    App->>Cal: request_ns
    Cal-->>App: Requested time
    App->>Cal: resume(free_until_ns, deadline)
    Cal->>Kernel: FREE_UNTIL, then RUN at the requested time
    Kernel-->>Cal: ACK each grant
    loop Each UPDATE before the guest next waits
        Kernel->>Cal: UPDATE(update_ns)
        Cal-->>App: Return update_ns and keep its ACK pending
        Note over Kernel: Guest waits for the UPDATE ACK
        App->>App: Bring simulation time to the reported time
        App->>Cal: proceed(free_until_ns, deadline)
        opt Limit changed
            Cal->>Kernel: FREE_UNTIL with the new limit
        end
        Cal-->>Kernel: ACK the held UPDATE
    end
    opt Guest requests another turn
        Kernel->>Cal: REQUEST(new_request_ns)
        Cal-->>Kernel: ACK
    end
    Kernel->>Cal: WAIT
    Cal-->>Kernel: ACK
    Cal-->>App: Return None
```

The latest `REQUEST` replaces the previous one, and `resume()` consumes it. The guest remains blocked between a held `UPDATE` and `proceed()`, with device watches disabled. In that interval the caller can run other work. During `connect()`, the calendar records and acknowledges `UPDATE` directly as part of the startup exchange. [Turn and UPDATE tests](../tests/timetravel_test.py)

<details>
<summary>Interfaces in this flow</summary>

- `TimeTravelCalendar.resume`, `TimeTravelCalendar.proceed`, `TimeTravelCalendar.request_ns`
- `bsuml.timetravel.GuestDevices`, `GuestDevices.transport_read_fds`, `GuestDevices.write_fds`, `GuestDevices.service`

</details>

## Service a waiting guest

The caller uses either socket readiness or an input notification to arrange a turn. `has_guest_input` reads the devices' actual input queues while the guest waits, including input queued before `WAIT`. `next_ns` gives the earliest request or pending interrupt time. A device with data awaiting a receive buffer can retry on later device readiness or the guest's next request.

```mermaid
sequenceDiagram
    participant App as Caller and event loop
    participant Cal as TimeTravelCalendar
    participant Dev as GuestDevices
    participant Kernel as Waiting UML kernel
    alt A watched device descriptor is ready
        App->>Cal: Device reader or writer callback
        Cal->>Cal: Disarm the device watches
        Cal->>App: on_ready()
    else Caller has queued guest input
        App->>Cal: devices_changed()
        Cal->>App: on_ready() while guest waits
    else Guest has just entered WAIT
        App->>Cal: has_guest_input and next_ns
    end
    App->>Cal: service_guest_output()
    Cal->>Dev: Poll read_fds and write_fds with timeout 0, then service()
    Cal-->>App: Device output serviced
    App->>App: Process that output and queue replies
    App->>Cal: deliver_guest_input(deadline)
    Cal->>Dev: deliver_input()
    opt Interrupt is due at the caller's now_ns()
        Cal->>Dev: flush_notifications()
        Dev->>Kernel: Interrupt request
        opt Kernel queries simulation time for the interrupt
            Kernel->>Cal: GET
            Cal-->>Kernel: ACK with guest time
        end
        Kernel-->>Dev: Interrupt acknowledgment
        Cal->>Dev: Service notification_fds until notifications_pending clears
    end
    Cal-->>App: Device watches rearmed
    App->>Cal: request_ns and next_ns
```

The waiting and running phases expose different read descriptors. `read_fds` may include outside input to be handled while the guest waits. `transport_read_fds` lists the descriptors the guest may block on during its turn. While settling interrupts the calendar polls its clock socket and the notification descriptors, including writes on those descriptors.

`deliver_guest_input()` publishes data to available buffers. The resulting interrupt can be scheduled separately at `max(now_ns, free_until_ns)` once the guest has received a free-run limit, or at `now_ns` before any grant. This preserves the time the guest was allowed to reach on its own. After delivering input and settling due interrupts, the caller checks the resulting `request_ns` before deciding whether to resume the guest. [Device scheduling tests](../tests/timetravel_test.py) · [Device hooks in the console sample](../samples/virtio_console_shell.py)

<details>
<summary>Interfaces in this flow</summary>

- `TimeTravelCalendar.next_ns`, `TimeTravelCalendar.has_guest_input`, `TimeTravelCalendar.devices_changed`, `on_ready`
- `TimeTravelCalendar.service_guest_output`, `TimeTravelCalendar.deliver_guest_input`
- `GuestDevices.read_fds`, `GuestDevices.has_input`, `GuestDevices.deliver_input`
- `GuestDevices.notification_fds`, `GuestDevices.has_notifications`, `GuestDevices.notifications_pending`, `GuestDevices.flush_notifications`

</details>

## Set up a Virtio backend

Each `VhostUserBackend` serves two split virtqueues with one mapped region and a separate socket for in-band interrupts. `config` supplies the optional bytes read by the guest through `GET_CONFIG`. The caller watches the backend's current `read_fds` and `write_fds` and calls `service()` when they are ready. After connection, the file descriptor lists change as channels open or replies need writing.

```mermaid
sequenceDiagram
    participant Dev as Device implementation
    participant Vhost as VhostUserBackend
    participant Driver as UML Virtio driver
    Dev->>Vhost: VhostUserBackend(path, config=...)
    Dev->>Vhost: listen()
    Driver->>Vhost: Connect to the backend socket
    Dev->>Vhost: service(readable, writable)
    Vhost->>Vhost: Accept the main connection
    loop The caller services each ready socket
        Driver->>Vhost: Query and negotiate features
        Driver->>Vhost: Share memory and send the backend request socket
        Driver->>Vhost: Set queue sizes and addresses, then enable queues
        Vhost-->>Driver: Feature results and requested acknowledgments
    end
    Dev->>Vhost: notification_fd
    Vhost-->>Dev: Interrupt request socket descriptor
```

The driver configures the memory region and queues through vhost-user. Replies are queued during reads and written when the caller services the writable descriptor. A queue starts when the driver kicks it. [Vhost-user protocol test](../tests/vhost_test.py)

<details>
<summary>Interfaces in this flow</summary>

- `bsuml.vhost.VhostUserBackend`, `VhostUserBackend.path`, `VhostUserBackend.listen`, `VhostUserBackend.read_fds`, `VhostUserBackend.write_fds`, `VhostUserBackend.service`

</details>

## Move buffers through a queue

A kick makes a queue index available from `service()`. Call `pop(index)` to take an available descriptor chain from an active queue. `None` means a buffer is unavailable. A guest transmit buffer supports `read()`, and a guest receive buffer supports `capacity` and `write(data)`. A transmit buffer has zero writable capacity and completes with length zero. The receive completion length is the number of bytes written. A completion must use the outstanding buffer from the same queue.

```mermaid
sequenceDiagram
    participant Driver as UML Virtio driver
    participant Vhost as VhostUserBackend
    participant Dev as Device implementation
    participant Buf as VhostBuffer
    Driver->>Vhost: VRING_KICK(queue index)
    Dev->>Vhost: service(readable, writable)
    Vhost->>Vhost: Start queue and queue a reply if requested
    Vhost-->>Dev: Tuple of kicked queue indices
    Dev->>Vhost: pop(index)
    Vhost-->>Dev: Available buffer
    alt Guest is transmitting
        Dev->>Buf: read()
        Buf-->>Dev: Transmit bytes
    else Fill a posted guest receive buffer
        Dev->>Buf: capacity
        Buf-->>Dev: Available byte count
        Dev->>Buf: write(data)
        Buf-->>Dev: Bytes written
    end
    Dev->>Vhost: complete(index, buffer, length, notify=...)
    Vhost->>Vhost: Publish the used-ring entry
    opt notify is true
        Vhost->>Vhost: Record an interrupt for the queue
    end
```

`complete()` updates the shared used ring immediately. With `notify=True` (the default), the interrupt waits for `flush_notifications()`. Use `notify=False` for a device that polls for completion, as the Virtio console sample does for guest output. [Buffer implementation](../src/bsuml/virtqueue.py) · [Console sample](../samples/virtio_console_shell.py)

<details>
<summary>Interfaces in this flow</summary>

- `VhostUserBackend.pop`, `VhostUserBackend.complete`, `bsuml.vhost.VhostBuffer`, `VhostBuffer.capacity`, `VhostBuffer.read`, `VhostBuffer.write`

</details>

## Flush and acknowledge Virtio interrupts

`has_notifications` indicates a completed queue needs an interrupt. At the chosen simulation time, the device implementation calls `flush_notifications()` to move those interrupts into the send queue. `notifications_pending` then tracks calls still queued or awaiting a reply. The backend sends only one interrupt request at a time on the separate `notification_fd`. Calls for a queue may share a notification before it is sent.

```mermaid
sequenceDiagram
    participant Dev as Device implementation
    participant Vhost as VhostUserBackend
    participant Driver as UML Virtio driver
    Dev->>Vhost: has_notifications
    Vhost-->>Dev: A completed queue needs an interrupt
    Dev->>Vhost: flush_notifications()
    Vhost->>Vhost: Queue BACKEND_VRING_CALL with NEED_REPLY
    loop While notifications_pending is true
        Dev->>Vhost: service(readable, writable)
        Vhost->>Driver: BACKEND_VRING_CALL
        Driver-->>Vhost: Reply with zero status
        Dev->>Vhost: service(readable, writable) to handle reply
        Vhost->>Vhost: Queue the next pending call if present
    end
```

When used with the calendar, expose each backend's `notification_fd` through `GuestDevices.notification_fds` and aggregate the two notification state properties across devices. The calendar provides the timing and drives this exchange through the device hooks. [Vhost-user protocol test](../tests/vhost_test.py) · [Calendar interrupt tests](../tests/timetravel_test.py)

<details>
<summary>Interfaces in this flow</summary>

- `VhostUserBackend.notification_fd`, `VhostUserBackend.has_notifications`, `VhostUserBackend.notifications_pending`, `VhostUserBackend.flush_notifications`

</details>

## Close the guest and device connections

The caller stops the kernel before closing the clock socket, then releases the calendar and device backends.

```mermaid
sequenceDiagram
    participant App as Caller
    participant Kernel as UML kernel
    participant Cal as TimeTravelCalendar
    participant Vhost as VhostUserBackend
    App->>Kernel: Stop and wait for the process
    App->>Cal: close()
    Cal->>Cal: Remove event-loop watches and close clock sockets
    App->>Vhost: close()
    Vhost->>Vhost: Close channels, unmap memory and remove the socket path
```

Closing the calendar clears the guest's pending request. For a failure handled by the runtime calendar, it closes its channels and reports the exception through `on_failure`. `resume()` or `proceed()` then returns `None` if the callback returns. The caller still owns process and backend cleanup. [Calendar cleanup tests](../tests/timetravel_test.py) · [Console sample](../samples/virtio_console_shell.py)

<details>
<summary>Interfaces in this flow</summary>

- `TimeTravelCalendar.close`, `on_failure`
- `VhostUserBackend.close`

</details>
