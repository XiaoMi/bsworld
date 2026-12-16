# BSWorld sequence diagrams

[Writing tests](../writing-tests.md)

BSWorld owns the test topology, the pytest lifecycle, and the attachment of Hosts to Controllers. The charts follow the execution contexts from [Simulation architecture](../architecture.md).

## Module dependencies

An arrow points from the caller to a Python component it directly depends on. BabbleSim PHY and the UML kernel are separate processes in the sequence charts.

```mermaid
flowchart LR
    World[BSWorld] --> Controller[BSController]
    World --> Clock[BSClock]
    World --> Phy[BS2G4PHY]
    World --> Uml[BSUML]
    Controller --> Clock
    Controller --> Phy
    Clock --> Phy
```

BSWorld owns the policy for integrating UML with a simulated Controller. BSUML provides the clock and device protocols to its caller. BSClock's BabbleSim adapter uses BS2G4PHY, while a custom clock can implement `SimulationClock` directly. [BSWorld dependencies](../../pyproject.toml) · [BSController dependencies](../../components/bscontroller/pyproject.toml) · [BSClock dependencies](../../components/bsclock/pyproject.toml) · [BSUML dependencies](../../components/bsuml/pyproject.toml)

| Module | What its charts explain |
| --- | --- |
| [BSController](../../components/bscontroller/docs/msc.md) | HCI, Controller configuration, radio, captures, and worker/session lifecycle |
| [BSClock](../../components/bsclock/docs/msc.md) | Integer microsecond timers, asyncio integration, the clock contract, and the BabbleSim clock |
| [BS2G4PHY](../../components/bs2g4phy/docs/msc.md) | Native PHY lifecycle, participants, wait/TX/RX, attenuation and interference |
| [BSUML](../../components/bsuml/docs/msc.md) | The UML time-travel calendar and the vhost-user backend for Virtio |

## Pytest session and artifacts

Pytest shares a run identity across workers. The `topo` fixture constructs one topology per test so each case has its own simulation and artifact directory.

```mermaid
sequenceDiagram
    participant Pytest
    participant Plugin as bsworld.plugin
    participant Env
    participant Test as Test coroutine
    participant T as BluetoothTopology

    Pytest->>Plugin: Load plugin and register --out-dir
    Plugin->>Env: resolve_run_identity()
    opt xdist workers
        Plugin->>Pytest: Put session identity in workerinput
    end
    Plugin->>Env: Env.detect() for bsworld_env
    Plugin->>T: Construct topo with hashed node ID and test log directory
    Plugin-->>Pytest: Yield topology
    Pytest->>Test: Run test with topo fixture
    Test->>T: Configure, start and run
    Plugin->>T: await stop() in fixture teardown
```

`--out-dir` sets the base directory. The `bsworld_env` fixture exposes the resolved `Env`, including its log location and `wall_clock_start` for capture timestamps and guest wall time. Each test's node ID determines its own log directory and simulation ID. The simulation clock advances independently of the wall-clock origin. [Pytest hooks and fixtures](../../src/bsworld/plugin.py) · [Environment](../../src/bsworld/env.py) · [Artifact layout](../artifacts.md)

## Topology lifecycle

The test configures and starts `BluetoothTopology` on its pytest loop. `BluetoothTopology.run()` moves the test scenario to a separate thread on simulation time and waits for its result.

```mermaid
sequenceDiagram
    participant Test as Test thread
    participant T as BluetoothTopology
    participant B as BabbleSimBackend
    participant Main as Simulation thread
    participant Guests as Attached UML Guests

    Test->>T: add_controller() and configure radio conditions
    T->>B: Reserve Controller endpoints and store configuration
    Test->>T: await start()
    T->>B: Start the prepared topology on wall time
    B-->>T: Simulation clock
    Test->>T: await run(main)
    T->>Main: Start thread and clock-driven asyncio loop
    Main->>Main: Await main()
    opt main leaves UML Guests open
        Main->>Guests: Stop while Controller loops still run
    end
    Main-->>Test: Result or exception
    Test->>T: await stop()
    T->>Main: Cancel main if still running and join
    T->>B: finish()
    T->>T: Clean remaining processes, sockets and test log
```

`BluetoothTopology.start()` freezes the layout, and the topology runs one `main()`. `env`, `sim_id` and `test_log_dir` identify the test's resources. If startup is cancelled, `BluetoothTopology.stop()` waits for the blocking startup operation to hand over those resources before closing them. [Topology](../../src/bsworld/topology.py) · [Backend](../../src/bsworld/backends/babblesim.py)

### Session startup and shutdown

BSWorld passes the reserved topology to `RadioSession`. The session synchronizes the Controller workers and the test clock before the test coroutine runs. On exit, the session releases the test clock's PHY participant before joining the workers.

```mermaid
sequenceDiagram
    participant World as BSWorld backend
    participant Session as BSController RadioSession
    participant Phy as BS2G4PHY PhySimulation
    participant Radio as BSController workers
    participant Clock as BSClock BabbleSimClock

    World->>Phy: Reserve Controller, clock and interference endpoints
    World->>Phy: Configure attenuation
    World->>Session: Construct with reserved endpoints
    World->>Session: Enter session
    Session->>Phy: Enter simulation and start PHY/helper processes
    loop Each endpoint in PHY device ID order
        alt Controller endpoint
            Session->>Radio: start(endpoint)
            Radio->>Phy: Connect own radio participant
        else Test clock endpoint
            Session->>Clock: connect()
            Clock->>Phy: Connect clock participant
        end
    end
    Session->>Phy: synchronize() registrations
    Session->>Clock: synchronize() first grant
    Session-->>World: Session clock ready
    Note over World,Radio: BSWorld runs main() and closes Hosts on live Controller loops
    World->>Session: Exit session
    Session->>Radio: Request all worker stops
    Session->>Clock: close() and release PHY participant
    Session->>Radio: close() and join workers
    Session->>Phy: Close simulation and PHY
    World->>World: Finalize shared trace and finish test cleanup
```

Startup and teardown use wall-time waits. Requesting all worker stops before releasing the test clock's grant lets the workers finish their PHY work. [BSWorld backend](../../src/bsworld/backends/babblesim.py) · [BSController session lifecycle](../../components/bscontroller/docs/msc.md#configuration-and-session-startup)

## Radio conditions and endpoint mapping

Before the PHY starts, a test configures attenuation between Controllers, interference sources or numeric device IDs. BSWorld resolves those endpoints to integer PHY device IDs and hands the layout to BS2G4PHY.

```mermaid
sequenceDiagram
    participant Test
    participant T as BluetoothTopology
    participant B as BabbleSimBackend
    participant Layout as PHY layout

    Test->>T: add_controller()
    T->>Layout: Reserve a device endpoint
    Test->>T: add_burst_interference() or add_wlan_interference() or add_playback_interference()
    T->>B: Register source and return InterferenceRef
    Test->>T: set_channel_attenuation()
    T->>B: Save channel configuration with test-level endpoints
    T->>B: start()
    B->>Layout: Reserve clock and interference endpoints
    B->>B: Resolve Controller and interference references to device IDs
    B->>Layout: Apply channel configuration with integer IDs
```

`add_controller()` returns a `BSController`, while `add_burst_interference()`, `add_wlan_interference()` and `add_playback_interference()` return `InterferenceRef` values. Both kinds of references can be used as a `PathEndpoint` in `set_channel_attenuation()`. Timed paths and interference windows use simulation microseconds.

`BabbleSimBackend` resolves static and timed paths before starting the session. The Controller's endpoint ID also determines its default Bluetooth address and capture names. [Writing radio tests](../writing-tests.md#radio-conditions) · [Attenuation and interference models](../../components/bs2g4phy/docs/msc.md#configure-attenuation-and-interference) · [BSWorld interference interfaces](../../src/bsworld/interference.py) · [Controller wrapper](../../src/bsworld/devices/bscontroller.py)

## Simulation time

### Test clock advances to a timer

The simulation thread and each Controller have separate PHY participants. When `main()` waits on a timer, BSClock requests a time grant through its waiting-only `BabbleSimClock` participant. The PHY can grant turns to other participants while the test clock waits.

```mermaid
sequenceDiagram
    accTitle: The test clock waits while other PHY participants run
    accDescr: BSClock asks the PHY for a time grant. The PHY serves other participants before the test clock receives its grant and the timer becomes due.
    participant Main as main() on simulation thread
    participant Clock as BSClock adapter and clock
    participant Phy as BabbleSim PHY
    participant Peers as Other PHY participants

    Main->>Clock: await asyncio.sleep(delay)
    loop Each idle step until timer is due
        Clock->>Phy: WAIT(target_us) through BS2G4PHY
        loop Other participants selected before the grant
            Phy-->>Peers: Grant a turn
            Peers->>Phy: Submit next radio or wait request
        end
        Phy-->>Clock: WAIT_END
        Clock->>Clock: Set now_us to target_us
    end
    Clock-->>Main: Resume coroutine at the deadline
```

`sleep_until_us()` sets an absolute integer deadline on the same clock. BSClock bounds each advance by the next timer and the configured step limit. [BSWorld simulation loop](../../src/bsworld/topology.py) · [BSClock and PHY grants](../../components/bsclock/docs/msc.md#run-on-a-babblesim-grant)

### Controller radio yields at timer deadlines

The Controller uses its radio's clock. If its next timer falls inside a long TX or RX, it asks the PHY to pause at that tick. This lets the Controller run Host work, poll its inbox or schedule a UML turn before the radio operation continues.

```mermaid
sequenceDiagram
    participant Host as Host on Controller loop
    participant Controller as BSController worker
    participant PHY as BabbleSim PHY

    Host->>Controller: Schedule work at a simulation tick
    Controller->>PHY: Start TX or RX with that recheck time
    PHY-->>Controller: Pause at the requested tick
    Controller->>Host: Run due Host callback at that tick
    opt Host sends a command during the pause
        Host->>Controller: Submit a complete H4 packet
    end
    Controller->>PHY: Continue or end this operation
```

Due work can change whether the Link Layer still wants the result. The Controller decides at the pause whether to continue. [Controller scheduling and radio](../../components/bscontroller/docs/msc.md#link-layer-procedures-and-radio-timing) · [Native pause exchange](../../components/bs2g4phy/docs/msc.md#pause-a-radio-operation-and-reevaluate)

## Controller calls and messages

`main()` sends work to a Controller through its inbox. Use `BSController.call()` for a result, `BSController.post()` for a callback or `BSController.submit()` for a coroutine that exchanges messages while it runs. The Controller starts each on its own loop.

```mermaid
sequenceDiagram
    participant Main as main() on simulation loop
    participant API as BSController wrapper
    participant Worker as Controller loop
    participant Task as Remote coroutine

    alt One result
        Main->>API: await call(fn, *args)
        API->>Worker: Queue coroutine for next inbox poll
        Worker->>Worker: Await fn(*args)
        Worker-->>Main: Result or exception
    else One-way action
        Main->>API: post(fn, *args)
        API->>Worker: Queue callback
        Worker->>Worker: Run callback at next inbox poll
    else Ongoing conversation
        Main->>API: submit(fn, *args)
        API->>Worker: Queue fn(channel, *args)
        API-->>Main: RemoteTask
        Worker->>Task: Run coroutine on Controller loop
        Main->>Task: RemoteTask.send() via Controller inbox
        Task-->>Main: Channel.send() wakes RemoteTask.receive()
        Task-->>Main: Result or exception for awaiting RemoteTask
    end
```

Messages toward the Controller run at its next inbox poll. `Channel.send()` posts messages toward `main()` immediately. The caller can await `RemoteTask.receive()` for the next message, await the task for the result or use `RemoteTask.done()` to check completion.

`RemoteTask.cancel()` propagates cancellation to the remote call. A caller waiting for a message receives the remote exception, or `RuntimeError` if the coroutine returned without sending. The Controller loop owns access to `BSController.host_port()`. [Controller wrapper](../../src/bsworld/devices/bscontroller.py) · [Remote tasks and channels](../../src/bsworld/remote.py)

## Bumble host attachment

Call `open_bumble_host()` from `main()` to attach and power on a Bumble Host in the Controller thread. The returned `BumbleHost` lets the test run functions there, and the context stack handles shutdown while the Controller is still available. [Writing Bumble tests](../writing-tests.md#bumble-hosts)

```mermaid
sequenceDiagram
    participant Main as main() on simulation loop
    participant API as BSWorld Bumble adapter
    participant Port as Controller HostPort
    participant Device as Bumble Device on Controller loop

    Main->>API: await open_bumble_host(stack, controller, name)
    API->>Port: On Controller loop, attach Bumble Host
    API->>Device: Set packet sink and await power_on()
    API-->>Main: BumbleHost
    Main->>API: await call(fn, *args) or submit(fn, *args)
    API->>Device: Execute fn with Device on Controller loop
    Main->>API: Close AsyncExitStack
    API->>Device: await power_off()
    API->>Port: Close HostConnection
```

`BumbleHost.call()` and `BumbleHost.submit()` pass the `Device` into the Controller-side function. The caller can return ordinary values and pass a returned Bumble object to a later Controller-side call. Attachment is released if power-on fails, and power-off cleanup runs while `BumbleHost.controller` is available. [Bumble adapter](../../src/bsworld/bumble.py)

### In-thread Host exchanges HCI

This example follows a Bumble function that waits for a command response. The Controller inbox determines when the function starts. The H4 exchange takes place within that Controller's thread.

```mermaid
sequenceDiagram
    participant Main as BSWorld simulation thread
    participant Worker as BSController worker inbox
    participant Host as In-thread Bumble Host
    participant Port as BSController H4 HostConnection
    participant HCI as Controller HCI

    Main->>Worker: BSController.call() or submit()
    Worker->>Host: Run Host function at inbox poll
    Host->>Port: Send complete H4 packet
    Port->>HCI: Handle command synchronously
    HCI-->>Port: Deliver response through call_soon()
    Port-->>Host: Deliver H4 packet to attached sink
    Host-->>Main: Function completes with result
```

The result returned to `main()` is the Host function's return value. The function may also handle later HCI events on the Controller loop. [BSWorld Bumble adapter](../../src/bsworld/bumble.py) · [BSController H4 transport](../../components/bscontroller/docs/msc.md#attach-a-host-and-exchange-h4-packets)

## UML guest lifecycle and console

Open `UmlGuest` inside `topo.run(main)`. The Controller thread boots the kernel and owns its console and Bluetooth devices. `UmlGuest.start()` returns when the guest first reaches `WAIT`. Use `UmlGuest.wait_log()` to wait for an application-ready line before driving the guest. [Writing UML tests](../writing-tests.md#uml-guests)

```mermaid
sequenceDiagram
    participant Main as main() on simulation loop
    participant Guest as UmlGuest and GuestShell
    participant Runtime as GuestRuntime on Controller loop
    participant VM as UML process
    participant Log as LogCapture

    Main->>Guest: async with UmlGuest or await start()
    Guest->>Runtime: submit serve(channel) on Controller
    Runtime->>Log: open() child output and console capture
    Runtime->>VM: Spawn, connect devices and wait for first WAIT
    Runtime-->>Guest: Signal boot handoff
    Main->>Guest: await shell.run() or await shell.run_many()
    Guest->>Runtime: post send_shell() to Controller
    Runtime->>Runtime: Queue console input and notify calendar
    VM->>Log: Virtio console output
    Main->>Guest: await wait_log(pattern, timeout=...)
    Guest->>Runtime: Call wait_log() on Controller
    Runtime->>Log: Match buffered or future line
    Log-->>Main: Matching line via Controller call
    Main->>Guest: Exit context or await stop()
    Guest->>Runtime: Signal end of serve()
    Runtime->>VM: Stop child before closing calendar socket
    Runtime->>Log: Stop and drain capture
```

`UmlGuest.shell` exposes `GuestShell.run()` and `GuestShell.run_many()`. These calls queue console input. `UmlGuest.wait_log()` matches console output, uses a simulation-time timeout in seconds and reports guest failures. The guest's `label` selects its deterministic kernel seed, and `controller` identifies the Controller that it uses for Bluetooth. `UmlGuest.stop()` closes the running guest, as does leaving the context. [Guest API and runtime](../../src/bsworld/uml/guest.py)

### UML exchanges HCI with a Controller

`TimeTravelScheduler` runs on the Controller loop. BSWorld chooses each run limit and maps `REQUEST` and `UPDATE` from nanoseconds to the containing integer microsecond. BSUML handles the clock protocol, and `GuestVirtio` connects the guest's Bluetooth queues to the H4 Host connection. [BSUML run and UPDATE protocol](../../components/bsuml/docs/msc.md#grant-a-turn-and-hold-at-update)

#### Submit a command after UPDATE

Before granting a waiting guest another turn, the scheduler services output the guest already submitted, then waits for ready Controller work to drain. It delivers queued input and checks the resulting `request_ns` before calling `resume()`. The initial `FREE_UNTIL` reaches `next_work_us()` or the end of the current microsecond, whichever is later. The Controller holds its PHY turn while the guest runs.

```mermaid
sequenceDiagram
    accTitle: A guest updates time and sends an HCI command
    accDescr: The scheduler waits for idle Controller work before resuming the guest. On an UPDATE it holds the guest until the reported microsecond, then allows the Bluetooth queue kick.
    participant CtlLoop as Controller loop
    participant Scheduler as TimeTravelScheduler
    participant Calendar as BSUML calendar
    participant Virtio as GuestVirtio
    participant Guest as UML kernel

    Guest->>Calendar: REQUEST then WAIT
    Scheduler->>Calendar: service_guest_output()
    Scheduler->>CtlLoop: Register when_idle()
    CtlLoop-->>Scheduler: Idle future completes
    Scheduler->>Calendar: deliver_guest_input(deadline)
    Scheduler->>Calendar: Read request_ns after delivery
    opt Guest request is due
        Scheduler->>Calendar: resume(free_until_ns, deadline)
        Calendar->>Guest: FREE_UNTIL then RUN
        Guest->>Calendar: UPDATE before notifying a device
        Calendar-->>Scheduler: Return update_ns and hold its ACK
        opt UPDATE is in a later microsecond
            Scheduler->>CtlLoop: Schedule at update_ns // 1000
            Scheduler->>CtlLoop: Register when_idle() at that tick
            CtlLoop-->>Scheduler: Idle future completes
        end
        Scheduler->>Calendar: proceed(end_ns, deadline)
        Calendar->>Guest: FREE_UNTIL if changed, then UPDATE ACK
        Guest->>Virtio: VRING_KICK for Bluetooth TX
        Virtio->>CtlLoop: Forward complete H4 command
        Virtio-->>Guest: Kick reply if requested
        Guest->>Calendar: WAIT
        Calendar-->>Guest: WAIT ACK
        Calendar-->>Scheduler: Return from proceed()
    end
```

For example, at 2,000 µs the guest can request `RUN` at 2,000,400 ns and receive a `FREE_UNTIL` of 2,500,000 ns if the Controller next acts at 2,500 µs. An `UPDATE` at 2,300,400 ns waits for the Controller to reach 2,300 µs. `proceed()` then limits the guest to the end of that microsecond, `(now_us + 1) * 1_000` or 2,301,000 ns, and acknowledges the update. Further updates can repeat the hold and proceed sequence before the guest waits. [Scheduler](../../src/bsworld/uml/scheduler.py) · [UPDATE scheduling test](../../tests/unit/uml/test_scheduler.py)

#### Deliver the event while the guest waits

The HCI command can queue a callback on the Controller loop. Once the guest is waiting, the callback puts the event into `GuestVirtio` and `devices_changed()` schedules device service. This example follows a guest with a posted receive buffer and no earlier run request before the interrupt.

```mermaid
sequenceDiagram
    accTitle: Deliver an HCI event and its Virtio interrupt to the waiting guest
    accDescr: The Controller queues an event for the guest. After ready work drains, the calendar fills the receive buffer. The interrupt is sent and acknowledged when it is due.
    participant CtlLoop as Controller loop
    participant Scheduler as TimeTravelScheduler
    participant Calendar as BSUML calendar
    participant Virtio as GuestVirtio
    participant Guest as Waiting UML kernel

    CtlLoop->>Virtio: on_packet(H4 event)
    Virtio->>Calendar: devices_changed()
    Calendar->>Scheduler: on_ready()
    Scheduler->>CtlLoop: Arm a device turn at now_us
    loop Each waiting turn for the event or its IRQ
        Scheduler->>Calendar: service_guest_output()
        Scheduler->>CtlLoop: Register when_idle()
        CtlLoop-->>Scheduler: Idle future completes
        Scheduler->>Calendar: deliver_guest_input(deadline)
        Calendar->>Virtio: deliver_input()
        opt Event queued and RX buffer available
            Virtio->>Guest: Publish H4 event in RX used ring
        end
        opt Interrupt is due
            Calendar->>Virtio: flush_notifications() and service IRQ socket
            Virtio->>Guest: BACKEND_VRING_CALL
            Guest-->>Virtio: Interrupt acknowledgment
        end
        Calendar-->>Scheduler: Return after settling due IRQs
        opt Interrupt is due later
            Scheduler->>Calendar: Read next_ns
            Scheduler->>CtlLoop: Arm next turn at next_ns // 1000
        end
    end
```

The event can reach the RX used ring at 2,300 µs in the example above. The interrupt can be sent at 2,301 µs, because BSUML schedules it no earlier than the last `FREE_UNTIL`. `next_ns` takes the earlier of the next request and the pending interrupt time. An interrupt can cause another `REQUEST`, so the scheduler checks it after input delivery and interrupt acknowledgment.

A waiting turn also runs for input or an interrupt with no guest request. If the guest has yet to post a receive buffer, `GuestVirtio` retains the HCI event for a later readiness notification or guest request. [Guest device adapter](../../src/bsworld/uml/virtio.py) · [BSUML waiting phase](../../components/bsuml/docs/msc.md#service-a-waiting-guest) · [BSUML interrupt exchange](../../components/bsuml/docs/msc.md#flush-and-acknowledge-virtio-interrupts) · [Ordering tests](../../tests/unit/uml/test_scheduler.py)

## Process ownership and logging

`BluetoothTopology` owns the signal handlers and final process cleanup. `GuestRuntime` starts and stops its UML process through `ProcessManager` and uses `LogCapture` to collect its output on the Controller loop.

```mermaid
sequenceDiagram
    participant Topology as BluetoothTopology
    participant Runtime as GuestRuntime
    participant PM as ProcessManager
    participant Child as UML process
    participant Pipe as LogCapture
    Topology->>PM: install_signal_handlers()
    Runtime->>Pipe: LogCapture.open()
    Runtime->>PM: spawn(..., log_fh=...)
    PM->>Child: Start process and redirect stdout and stderr
    PM-->>Runtime: Proc handle
    Child-->>Pipe: Output bytes
    Runtime->>Pipe: Drain FIFO and record complete lines
    Runtime->>PM: stop(proc)
    PM->>Child: Stop and wait for owned process
    Runtime->>Pipe: Stop capture and close file descriptors
    Topology->>PM: cleanup() remaining processes
    Topology->>PM: restore_signal_handlers()
```

`LogCapture.drain()` services the FIFO from the device poll even during a blocking protocol exchange. `LogCapture.wait_log()` matches lines from that output or the Virtio console. The Controller can close a guest while the other PHY participants continue. BSWorld diagnostics in `bsworld.log` use host wall time. [Process manager](../../src/bsworld/runtime/proc.py) · [Log capture](../../src/bsworld/runtime/pipe.py) · [Artifact layout](../artifacts.md)

## Maintain these charts

Component READMEs explain how to call the API, including parameters, defaults and runnable examples. Link each concept that needs a timing explanation to the relevant chart. Introduce the scenario and its owner before the diagram. Name the entry points and link the definitions for field and packet details.

Keep the detailed protocol exchange with the component that owns it. The cross-module chart explains when that exchange matters to BSWorld and links to the component flow. Check the sequence against its source and tests and preview the edited Mermaid block.
