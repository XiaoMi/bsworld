# BSController sequence diagrams

[BSController guide](../README.md)

Dashed arrows show returns or deferred delivery. Each Controller worker owns one event loop, one radio and one HCI Host attachment. HCI input from the attached Host runs in that worker. Calls from other threads enter the worker's inbox.

## Configuration and session startup

`RadioController` resolves its settings at construction. `RadioSession` then starts the shared PHY and one worker for each Controller, and prepares a separate PHY clock for the caller.

```mermaid
sequenceDiagram
    actor App as Application
    participant Config as ControllerConfig
    participant Worker as RadioController
    participant Session as RadioSession
    participant Sim as PhySimulation
    participant Clock as BabbleSimClock
    App->>Worker: RadioController(name, config=...)
    Worker->>Config: resolve(config, name)
    alt JSON file
        Config->>Config: load and from_mapping
    else Mapping
        Config->>Config: from_mapping
    else Instance or None
        Config->>Config: Use supplied instance or defaults
    end
    App->>Session: RadioSession(simulation, controllers, ...)
    opt Caller left endpoints to the session
        Session->>Sim: add_device() for each missing endpoint
    end
    Session->>Clock: Construct with the session clock endpoint
    App->>Session: Enter context
    Session->>Sim: Start shared PHY
    loop Each endpoint in PHY device ID order
        alt Controller endpoint
            Session->>Worker: start(endpoint)
            Worker->>Worker: Start thread and connect its radio
            Worker-->>Session: Event loop ready
        else Host clock endpoint
            Session->>Clock: connect()
        end
    end
    Session->>Sim: synchronize()
    Session->>Clock: synchronize()
    Session-->>App: Running session
    App->>Session: run(main, max_idle_step_us=...)
    Session->>Clock: Use clock in AsyncioSimulationEventLoop
    Session-->>App: Coroutine result
```

A mapping applies built-in defaults, `defaults`, the named Controller entry and keyword overrides in that order. `merged()` returns a new frozen config and warns about entries it skips. Direct construction validates each value. `load()` propagates file and JSON failures. `template()` emits the built-in defaults as editable JSON. Field ranges and names are listed in the [configuration reference](../README.md#configuration).

A session can use caller-reserved endpoints from the same simulation. Each Controller and the session clock need distinct endpoints. `start()` waits for the worker loop to be ready on wall time. The PHY synchronization barrier requires all its participants. `run()` runs the caller's coroutine on the session clock and uses `max_idle_step_us` to bound idle polls.

`ControllerConfig.resolve()` accepts a `ConfigSource`. Configuration values are available through `RadioController.config`. For applications managing their own event loop, `RadioSession.clock` exposes the test clock and `RadioSession.controllers` records the reserved Controller endpoints. [Configuration source](../src/bscontroller/config.py) · [Session source](../src/bscontroller/runtime/session.py)

## Calls from another thread

Use `RadioController.call()` when an application needs a result from a coroutine on the Controller loop. `RadioController.post()` queues a callback for the same inbox poll. The Controller owns when the work starts.

```mermaid
sequenceDiagram
    actor App as Calling thread
    participant Worker as RadioController
    participant Calls as RemoteCalls
    participant Inbox as Worker inbox
    participant EventLoop as Controller loop
    alt Await a coroutine result
        App->>Worker: call(function, *args)
        Worker->>Calls: start(bound coroutine factory)
        Calls->>Worker: post(start callback)
        Worker->>Inbox: Enqueue callback
        Worker-->>App: asyncio Future
        EventLoop->>Inbox: Drain at next simulation sync point
        Inbox-->>EventLoop: Start coroutine on owner loop
        alt Coroutine completes
            EventLoop-->>App: Result or exception
        else Caller cancels after start
            App->>Worker: Cancel returned Future
            Worker->>Inbox: Queue task cancellation
            Inbox-->>EventLoop: Cancel coroutine
        end
    else Send a plain callback
        App->>Worker: post(function, *args)
        Worker->>Inbox: Enqueue callback
        EventLoop->>Inbox: Drain at next simulation sync point
        Inbox-->>EventLoop: Invoke callback on owner loop
    end
```

The worker polls at absolute multiples of `inbox_poll_us`, which defaults to 100,000 simulation microseconds. A pending PHY transaction can pause at the poll. `post()` reports callback failures through the worker loop's exception handler. A cancelled future can prevent a coroutine from starting. `RemoteCalls.stop()` fails pending calls and prevents new ones.

<details>
<summary>Interfaces in this flow</summary>

- `RadioController.call`, `RadioController.post`, `RadioController.inbox_poll_us`, `DEFAULT_INBOX_POLL_US`, `RemoteCalls`, `RemoteCalls.start`, `RemoteCalls.stop`

</details>

## Attach a Host and exchange H4 packets

The Host attaches on the Controller's loop after `RadioController.host_port()` becomes ready. Each attachment has a `HostConnection` for complete H4 packets. A stream transport can put `H4Parser` in front of that connection to handle partial reads.

```mermaid
sequenceDiagram
    participant Host as Host on Controller loop
    participant Worker as RadioController
    participant Port as HostPort
    participant Conn as HostConnection
    participant Parser as H4Parser
    participant HCI as Controller HCI
    Host->>Worker: await host_port()
    Worker-->>Host: HostPort
    Host->>Port: attach(host_sink)
    Port->>HCI: Install output sink
    Port-->>Host: HostConnection
    alt Transport provides byte chunks
        Host->>Parser: feed_data(chunk)
        loop Each complete packet
            Parser->>Conn: on_packet(packet)
            Conn->>HCI: on_packet(packet)
        end
    else Already framed H4
        Host->>Conn: on_packet(packet)
        Conn->>HCI: on_packet(packet)
    end
    HCI-->>Conn: Deliver complete H4 on a ready callback
    Conn-->>Host: host_sink.on_packet(packet)
    Host->>Conn: close()
    Conn->>HCI: Detach sink
```

Both directions use complete H4 frames including the packet-type byte. `H4Parser.feed_data()` can deliver multiple frames synchronously, keeps a partial frame in its buffer, and raises on an unknown H4 type. Only one Host can be attached at a time. Detach clears the sink and prevents queued output for that attachment from reaching it.

<details>
<summary>Interfaces in this flow</summary>

- `RadioController.host_port`, `HostPort`, `HostPort.attach`, `HostConnection`, `HostConnection.on_packet`, `HostConnection.close`, `TransportSink`, `TransportSink.on_packet`
- `hci`, `H4Parser`, `H4Parser.feed_data`, `H4Parser.sink`, `H4Parser.buffer`

</details>

## HCI codec and command dispatch

The codec converts between H4 bytes and packet objects. For live input, the Controller checks command support and uses the selected codec before dispatching a handler. A command can return an immediate result, then emit procedure events as the radio work completes.

```mermaid
sequenceDiagram
    actor Host as Host or codec caller
    participant Codec as HCI packet codec
    participant HCI as Controller HCI
    participant Procs as LE procedures
    participant Sink as Host sink
    Host->>Codec: Construct packet and bytes(packet)
    Codec-->>Host: Complete H4 bytes
    alt Decode a packet as data
        Host->>Codec: HCI_Packet.from_bytes(packet)
        Codec-->>Host: Typed command, event, ACL, ISO or custom packet
    else Dispatch on a Controller
        Host->>HCI: on_packet(packet)
        alt HCI command
            HCI->>Codec: Split opcode and decode supported parameters
            HCI->>Procs: Dispatch configured and allowed command
            Procs-->>HCI: Return parameters or async status
            opt Command has a response
                HCI-->>Sink: Command Complete or Command Status
            end
            opt Procedure emitted immediate enabled events
                HCI-->>Sink: Events after command response
            end
            opt Accepted asynchronous procedure
                Procs-->>HCI: Later procedure result or notification
                HCI-->>Sink: Enabled HCI event
            end
        else ACL or ISO data
            HCI->>Codec: Decode packet
            HCI->>Procs: Submit Host data
        end
    end
```

The command and event registries select classes by opcode, event code or subevent code. Unsupported commands and malformed parameters follow HCI error paths, including Command Status for asynchronous commands. The normal Host Number Of Completed Packets command has no success response. Event masks determine which optional notifications the Host sees. `HCI_Reset_Command` drops active Link Layer procedures and restores Host-facing state before its Command Complete. [HCI dispatch](../src/bscontroller/hci/controller.py) · [Reset handler](../src/bscontroller/hci/le.py)

`HCI_Packet.from_bytes()` dispatches to command, event, ACL or ISO decoders. `HCI_Command`, `HCI_Event` and `HCI_Extended_Event` register schemas. `HCI_Object` and `HCI_Dataclass_Object` encode their fields, including `Address` values and feature masks. [HCI packet schemas](../src/bscontroller/hci/packets.py) · [Field encodings](../src/bscontroller/serialization.py) · [Address](../src/bscontroller/address.py)

`RadioBackend.supported_commands` lists implemented opcodes. `HCI_Command.command_classes` can also contain a codec for an opcode outside that allow-list. Use both to look up the packet class for a supported command. [Command support declaration](../src/bscontroller/hci/backend.py)

```python
from bscontroller.hci import HCI_Command
from bscontroller.hci.backend import RadioBackend

for opcode in sorted(RadioBackend.supported_commands):
    packet_type = HCI_Command.command_classes[opcode]
    print(f"0x{opcode:04X} {packet_type.__name__}")
```

The Link Layer carries out the work admitted by these handlers. The procedure diagrams follow the main paths for [advertising](#schedule-an-advertising-event), [scanning](#scan-and-report-an-advertisement), [ACL links](#establish-an-acl-link-and-move-data), [periodic synchronization](#acquire-periodic-advertising-synchronization) and [ISO streams](#set-up-iso-streams-and-move-sdus).

## Link Layer procedures and radio timing

Link Layer roles share one radio. Before starting a TX or RX, `BabbleSimRadio` lets the Controller loop run due work at each earlier deadline. The same loop runs the work due during a PHY pause. A callback can end or reschedule the role's work.

```mermaid
sequenceDiagram
    accTitle: The Controller services timers around a radio operation
    accDescr: The radio waits for timers before starting an operation. During an operation, a PHY pause lets the Controller run due work and decide whether to continue.
    participant Role as Link Layer role
    participant Radio as BabbleSimRadio
    participant EventLoop as Controller loop on BSClock
    participant Conn as BS2G4PHY PhyConnection

    Role->>Radio: Plan TX or RX at start_us
    Radio->>EventLoop: await run_due_now(plan_us)
    EventLoop-->>Radio: Next timer deadline or None
    loop Role active and deadline before start_us
        Radio->>Conn: await wait(deadline_us)
        Conn-->>Radio: Wait complete
        Radio->>Radio: Set now_us to deadline_us
        Radio->>EventLoop: await run_due_now(plan_us)
        EventLoop-->>Radio: Next timer deadline or None
    end
    alt Role still wants the operation
        Radio->>Conn: Start TX or RX with recheck_us
        loop Each PHY pause
            Conn->>Radio: reevaluate(recheck_us, abort_us)
            Radio->>Radio: Update radio clock
            Radio->>EventLoop: await run_due_now()
            EventLoop-->>Radio: Next timer deadline or None
            Radio-->>Conn: Updated abort and recheck times
        end
        Conn-->>Radio: Completion or reception
        Radio-->>Role: Exclusive TX end or receive result
    else Role ended while processing due work
        Radio-->>Role: Return at the current tick
    end
```

`BabbleSimRadio.attach_loop()` takes a `DueWorkLoop` on the radio's own `clock`. `ControllerEventLoop.run_due_now()` returns the next timer deadline once ready work drains. `plan_us` records the Link Layer's expected return time and helps `next_work_us()` report the next timer, planned Link Layer action or idle waiter. The Controller uses integer microseconds for all three.

`wanted()` is checked after each drain, including before the PHY request starts. At a pause, a role that has ended sets the abort to the current tick. For RX, `interrupt_at_us()` can also reduce the deadline. `Radio.receive()` has separate bounds for address search and reception, and a `Received` result carries the PDU, timing, CRC status, signal strength and PHY. [Radio scheduling](../src/bscontroller/radio/babblesim.py) · [Native recheck exchange](../../bs2g4phy/docs/msc.md#pause-a-radio-operation-and-reevaluate)

<details>
<summary>Interfaces in this flow</summary>

- `ControllerEventLoop`, `ControllerEventLoop.now_us`, `ControllerEventLoop.run_due_now`, `ControllerEventLoop.next_work_us`, `ControllerEventLoop.idle`
- `radio.PHY_TIME_UNITS_PER_SECOND`, `radio.Phy`, `Phy.address_us`, `Phy.airtime_us`, `channel_frequency_mhz`, `crc24`, `Received`
- `Radio`, `Radio.now_us`, `Radio.earliest_start_us`, `Radio.advance_toward_us`, `Radio.settle`, `Radio.transmit`, `Radio.receive`, `wait_until_us`, `RadioSwitch`, `RadioSwitch.earliest_start_us`, `RadioSwitch.complete`
- `BabbleSimRadio.now_us`, `BabbleSimRadio.clock`, `BabbleSimRadio.connection`, `BabbleSimRadio.switch`, `BabbleSimRadio.on_air_packet`, `BabbleSimRadio.earliest_start_us`, `BabbleSimRadio.advance_toward_us`, `BabbleSimRadio.settle`, `BabbleSimRadio.transmit`, `BabbleSimRadio.transmit_frame`, `BabbleSimRadio.receive`
- `Received.pdu`, `Received.rssi`, `Received.start_us`, `Received.end_us`, `Received.valid_crc`, `Received.phy`, `Received.coding`, `RadioSwitch.switch_time_us`, `RadioSwitch.state`, `RadioSwitch.end_us`

</details>

### Schedule an advertising event

The Host loads parameters and data, then enables an advertising context. The Link Layer's advertising role asks for radio time when the enabled context has an event due.

```mermaid
sequenceDiagram
    actor Host
    participant HCI as Controller HCI
    participant Adv as Advertising service
    participant Roles as Link Layer advertising role
    participant Radio
    Host->>HCI: Set advertising parameters and data
    HCI->>Adv: Configure legacy or extended advertising
    HCI-->>Host: Command Complete
    Host->>HCI: LE Set Advertising Enable or LE Set Extended Advertising Enable
    HCI->>Adv: Validate and enable selected advertising
    Adv->>Roles: Start advertising context
    HCI-->>Host: Command Complete
    loop Enabled advertising set
        Roles->>Roles: Prepare due event and radio reservation
        Roles->>Radio: Transmit advertising PDU
        opt Scannable or connectable event
            Roles->>Radio: Listen for a peer request
        end
    end
```

Legacy advertising uses one context. Extended advertising uses indexed sets and validates the requested set changes before enabling them. The advertising role supplies the next event to radio arbitration. [Advertising service](../src/bscontroller/linklayer/advertising_service.py) · [Advertising role](../src/bscontroller/linklayer/advertiser.py).

<details>
<summary>Interfaces in this flow</summary>

- `HCI_LE_Set_Advertising_Enable_Command`, `HCI_LE_Set_Extended_Advertising_Enable_Command`

</details>

### Scan and report an advertisement

An enabled scanner opens receive windows on the radio. Qualifying advertising PDUs reach the HCI report builder with the scanner's current settings.

```mermaid
sequenceDiagram
    actor Host
    participant HCI as Controller HCI
    participant Procs as LE scanning procedures
    participant Roles as Discovery service and scanner
    participant Radio
    Host->>HCI: LE Set Scan Enable or LE Set Extended Scan Enable
    HCI->>Procs: Validate settings, duplicate mode and duration
    Procs->>Roles: enable_scanning()
    Roles-->>HCI: Status
    HCI-->>Host: Command Complete
    Roles->>Radio: Receive in a scan window
    Radio-->>Roles: Received advertising PDU
    opt Advertisement passes link checks
        Roles-->>Procs: on_advertisement via NotificationAdapter
        Procs->>Procs: Apply report format, event mask and duplicate rules
        Procs-->>HCI: Advertising Report or Extended Advertising Report
        HCI-->>Host: Deferred H4 event
    end
```

The Scanner uses its active context for timing and packet qualification. Active scanning can also solicit a scan response. Extended advertising may collect auxiliary fragments before building one or more HCI reports. [Scan enable](../src/bscontroller/hci/scanning.py) · [Scanning radio operations](../src/bscontroller/linklayer/scanning_radio.py) · [Report conversion](../src/bscontroller/hci/events.py).

<details>
<summary>Interfaces in this flow</summary>

- `HCI_LE_Set_Scan_Enable_Command`, `HCI_LE_Set_Extended_Scan_Enable_Command`, `HCI_LE_Advertising_Report_Event`, `HCI_LE_Extended_Advertising_Report_Event`

</details>

### Establish an ACL link and move data

The Host initiates a connection, then uses the returned handle to send ACL data and request Link Layer changes. The connection's event executor schedules the data and control PDUs.

```mermaid
sequenceDiagram
    actor Host
    participant HCI as HCI connection procedures
    participant LL as Initiating and connection roles
    participant Radio
    Host->>HCI: LE Create Connection or LE Extended Create Connection
    HCI->>LL: Start initiating with validated timing and peer selection
    HCI-->>Host: Command Status
    LL->>Radio: Receive a matching advertisement and initiate the link
    LL-->>HCI: on_connected with a connection snapshot
    HCI-->>Host: Enabled LE Connection Complete event
    opt Host requests a negotiated PHY change
        Host->>HCI: LE Set PHY
        HCI->>LL: Request PHY update for the handle
        HCI-->>Host: Command Status
        LL->>Radio: Exchange PHY control PDUs at connection events
        LL-->>HCI: on_phy_updated
        HCI-->>Host: Enabled LE PHY Update Complete event
    end
    Host->>HCI: HCI ACL data for the connection handle
    HCI->>LL: Acquire ACL buffer credit and queue the fragment
    LL->>Radio: Exchange PDUs at connection events
    opt Peer ACL data accepted
        LL-->>HCI: on_acl_received
        HCI-->>Host: HCI ACL data when Host flow control permits
    end
    LL-->>HCI: on_acl_completed
    HCI-->>Host: Number Of Completed Packets
    Host->>HCI: Disconnect
    HCI->>LL: Request termination
    HCI-->>Host: Command Status
    LL-->>HCI: on_disconnected
    HCI-->>Host: Disconnection Complete for the established handle
```

`HCI_LE_Set_PHY_Command` reports admission with Command Status and can report the result with `HCI_LE_PHY_Update_Complete_Event`. `HCI_LE_Set_Data_Length_Command` returns Command Complete, and a change to the effective limits can produce `HCI_LE_Data_Length_Change_Event`. Connection updates and encryption also use the connection's control procedures. The HCI layer owns Host-facing ACL credits and packet completions. [HCI connection procedures](../src/bscontroller/hci/connection.py) · [Link Layer control procedures](../src/bscontroller/linklayer/llcp.py) · [Supported features](../README.md#supported-features)

<details>
<summary>Interfaces in this flow</summary>

- `HCI_LE_Create_Connection_Command`, `HCI_LE_Extended_Create_Connection_Command`, `HCI_Disconnect_Command`, `HCI_Disconnection_Complete_Event`, `HCI_Number_Of_Completed_Packets_Event`

</details>

### Acquire periodic advertising synchronization

The Host asks the Controller to follow a periodic advertiser. The synchronization role acquires the train before publishing the new sync handle and receiving scheduled periodic events.

```mermaid
sequenceDiagram
    actor Host
    participant HCI as HCI scanning procedures
    participant Sync as Discovery service and synchronization role
    participant Radio
    Host->>HCI: LE Periodic Advertising Create Sync
    HCI->>Sync: start_synchronizing with a pending sync handle
    HCI-->>Host: Command Status
    Sync->>Radio: Find matching advertiser and acquire periodic train
    alt Train acquired
        Sync-->>HCI: on_sync_established
        HCI-->>Host: Enabled Periodic Advertising Sync Established event
        loop Scheduled train events
            Sync->>Radio: Receive periodic PDU or PAwR subevent
            opt Reporting enabled and report accepted
                Sync-->>HCI: on_periodic_report
                HCI-->>Host: Periodic Advertising Report
            end
        end
    else Acquisition fails
        Sync-->>HCI: on_sync_established with failure status
        HCI-->>Host: Enabled Sync Established event with failure
    end
```

Acquisition publishes the reserved handle as an established sync only after receiving the periodic train. Sync transfer can establish synchronization from information received over an ACL connection. Reporting and PAwR options determine the later notifications and receive windows. [HCI sync commands](../src/bscontroller/hci/scanning.py) · [Synchronization role](../src/bscontroller/linklayer/synchronization.py) · [Supported features](../README.md#supported-features).

<details>
<summary>Interfaces in this flow</summary>

- `HCI_LE_Periodic_Advertising_Create_Sync_Command`, `HCI_LE_Periodic_Advertising_Sync_Established_Event`, `HCI_LE_Periodic_Advertising_Report_Event`, `HCI_LE_Periodic_Advertising_Sync_Transfer_Command`

</details>

### Set up ISO streams and move SDUs

Connected ISO starts from an ACL link. Broadcast ISO transmits a BIG or follows a broadcaster through periodic synchronization. For either stream, the Host configures a data path before exchanging SDUs with the Controller.

```mermaid
sequenceDiagram
    actor Host
    participant HCI as HCI ISO procedures
    participant LL as Link Layer CIG and BIG roles
    participant Radio
    alt Connected ISO on an existing ACL link
        Host->>HCI: LE Set CIG Parameters
        HCI->>LL: Configure group and allocate CIS handles
        HCI-->>Host: Command Complete with handles
        Host->>HCI: LE Create CIS
        HCI->>LL: Plan CIS setup over associated ACL links
        HCI-->>Host: Command Status
        LL-->>HCI: CIS establishment result
        HCI-->>Host: Enabled CIS Established event
    else Broadcast ISO
        Host->>HCI: LE Create BIG or LE BIG Create Sync
        HCI->>LL: Schedule BIG transmission or synchronize to BIS
        HCI-->>Host: Command Status
        LL-->>HCI: BIG creation or synchronization result
        HCI-->>Host: Enabled BIG result event
    end
    opt Stream established and Host configures an ISO data path
        Host->>HCI: LE Setup ISO Data Path
        HCI->>LL: Configure data path for handle and direction
        HCI-->>Host: Command Complete
        opt Host transmit path
            Host->>HCI: HCI ISO data fragments
            HCI->>HCI: Assemble SDU with Host credits
            HCI->>LL: Enqueue complete SDU
            LL->>Radio: Transmit at CIS or BIS events
        end
        opt Host receive path
            Radio-->>LL: Received isochronous data
            LL-->>HCI: on_iso_received with SDU
            HCI-->>Host: HCI ISO frames
        end
    end
```

Connected streams schedule work alongside ACL events. Broadcast transmit uses periodic advertising to announce BIG information, and broadcast synchronization starts from an established periodic sync. The HCI ISO layer assembles incoming Host fragments and returns credits. The Link Layer owns isochronous scheduling and ISOAL framing. [HCI ISO procedures](../src/bscontroller/hci/iso.py) · [CIS scheduling](../src/bscontroller/linklayer/cig.py) · [Broadcast ISO](../src/bscontroller/linklayer/broadcast.py) · [Supported features](../README.md#supported-features).

<details>
<summary>Interfaces in this flow</summary>

- `HCI_LE_Set_CIG_Parameters_Command`, `HCI_LE_Create_CIS_Command`, `HCI_LE_Create_BIG_Command`, `HCI_LE_BIG_Create_Sync_Command`, `HCI_LE_Setup_ISO_Data_Path_Command`, `HCI_LE_Remove_ISO_Data_Path_Command`

</details>

## Capture and shutdown

Each worker writes its own HCI and radio captures. The session closes the workers before the caller finalizes any shared Ellisys trace.

```mermaid
sequenceDiagram
    actor App as Application
    participant Session as RadioSession
    participant Worker as RadioController
    participant Capture as Capture writers
    participant Clock as Session clock
    participant PHY as Shared PHY
    opt HCI or radio capture configured
        Worker->>Capture: Write H4 or radio packet with simulation timestamp
    end
    opt Shared Ellisys trace configured
        Worker->>Capture: record_tx(packet)
    end
    App->>Session: Exit context
    loop Each worker
        Session->>Worker: stop()
    end
    Session->>Clock: close and release grant
    loop Each worker
        Session->>Worker: close and join
        Worker->>Worker: Stop remote calls and finish local cleanup
        Worker->>Capture: Close per-worker files
        Worker->>PHY: Close radio endpoint
    end
    Session->>PHY: Close shared PHY
    Session-->>App: Return or propagate failure
    opt Shared Ellisys trace configured
        App->>Capture: EllisysCapture.close()
        Capture->>Capture: Sort TX records and write final trace
    end
```

A configured `wall_clock_start` places simulation time zero on a UTC timeline for BTSnoop and PCAPNG. `capture_start_us()` accepts timezone-aware datetimes at or after the Unix epoch. Ellisys records use elapsed simulation nanoseconds and the shared capture sorts the records at close. [Capture formats and settings](../README.md#hci-and-radio-captures).

`stop()` requests worker shutdown and returns immediately. Before joining multiple workers, request every stop and release the shared clock grant. `close()` waits on wall time and propagates worker errors. `ControllerEventLoop.finish()` permits local asynchronous finalizers to run once the worker stops asking for PHY grants. Close the shared Ellisys capture after all producers stop.

<details>
<summary>Interfaces in this flow</summary>

- `RadioController.hci_snoop_file`, `RadioController.rf_pcap_file`, `RadioController.ellisys_capture`, `EllisysCapture`, `EllisysCapture.path`, `EllisysCapture.record_tx`, `EllisysCapture.close`, `EllisysCapture.__enter__`, `EllisysCapture.__exit__`
- `capture_time.UNIX_EPOCH`, `capture_time.capture_start_us`, `BtsnoopWriter`, `BtsnoopWriter.clock`, `BtsnoopWriter.capture`, `BtsnoopWriter.__enter__`, `BtsnoopWriter.__exit__`, `PcapngWriter`, `PcapngWriter.write`, `write_ellisys`, `AirPacket`
- `RadioSession.__exit__`, `RadioController.stop`, `RadioController.close`, `ControllerEventLoop.finish`, `RADIO_WORKER_JOIN_TIMEOUT_SECONDS`
- `AirPacket.start_us`, `AirPacket.channel`, `AirPacket.access_address`, `AirPacket.phy`, `AirPacket.coding`, `AirPacket.packet`, `AirPacket.rssi`, `AirPacket.crc_valid`

</details>
