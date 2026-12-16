# BS2G4PHY sequence diagrams

[BS2G4PHY guide](../README.md)

BS2G4PHY owns the Python interface to a native BabbleSim 2.4 GHz PHY. `PhySimulation` allocates device IDs and manages processes. `PhyConnection` registers a participant and exchanges timed requests over native FIFOs. The native PHY grants one participant at a time. API timestamps are absolute integer microseconds unless a parameter explicitly asks for a duration. Connection and I/O timeouts use wall-clock seconds.

## Allocate devices and run the PHY

Allocate every participant before entry. Device IDs follow reservation order, including interference, which makes their ordering reproducible. A `PhyEndpoint` names the state directory and ID. Its `connection()` creates the transport, and `connect()` registers it with a lock file and opens its FIFOs. Caller-managed participants own their connections. The simulation owns and stops the managed interference processes and the PHY. [TX/RX sample](../samples/tx_rx.py)

```mermaid
sequenceDiagram
    participant App as Caller
    participant Sim as PhySimulation
    participant Process as PhyProcess
    participant PHY as Native PHY
    participant Device as Caller-managed connection
    App->>Sim: add_device()
    Sim-->>App: PhyEndpoint(dev_id, state_dir)
    opt Managed interference
        App->>Sim: add_interference(source)
        Sim-->>App: Device ID
    end
    opt Use a channel configuration
        App->>Sim: configure_channel(channel)
    end
    App->>Sim: Enter context
    Sim->>Process: Validate build outputs and start PHY
    Process->>PHY: Start with device count and channel configuration
    PHY-->>Sim: PHY ready lock
    Sim->>Sim: Start managed interference processes
    App->>Device: endpoint.connection() and connect()
    Device->>PHY: Publish registration lock and open FIFOs
    App->>Sim: synchronize()
    Sim-->>App: All device registration locks are present
    App->>Device: close()
    Device->>PHY: DISCONNECT and release registration
    App->>Sim: Exit context after all caller devices leave
    Sim->>Sim: Stop managed sources
    Sim->>Process: Close PHY context
    Process->>PHY: Wait for normal exit or terminate
    Process->>Process: Close log and remove state directory
```

The PHY opens participant FIFOs in ID order. Start participants so earlier connections can progress while later participants join. The registration barrier waits for locks and reports a timeout or an early PHY exit. The default connection mode uses nonblocking FIFO operations on a wall-clock asyncio loop. `blocking=True` allows a simulation-time loop to own the connection while other blocking participants run in their own threads. [Simulation lifecycle](../src/bs2g4phy/simulation.py) · [Connection contract](../src/bs2g4phy/device.py)

<details>
<summary>Interfaces in this flow</summary>

- `PhySimulation`, `PhySimulation.__enter__`, `PhySimulation.__exit__`, `PhySimulation.add_device`, `PhySimulation.add_interference`, `PhySimulation.configure_channel`, `PhySimulation.synchronize`, `PhySimulation.sim_id`, `PhySimulation.log_dir`, `PhySimulation.state_dir`, `PhySimulation.channel`, `PhySimulation.results_dir`
- `PhyEndpoint`, `PhyEndpoint.dev_id`, `PhyEndpoint.state_dir`, `PhyEndpoint.connection`, `PhyConnection`, `PhyConnection.connect`, `PhyConnection.close`, `PhyConnection.blocking`, `PhyConnection.prefix`, `PhyConnection.read_fd`, `PhyConnection.write_fd`, `BSIM_CONNECT_TIMEOUT_SECONDS`

</details>

## Configure attenuation and interference

Choose `ChannelAttenuation` to use the native multiatt model. Each override has a direction from TX device ID to RX device ID. The model interpolates between consecutive `TimedAttenuation` points. You can either provide `matrix_file` or supply lists of static and timed paths. The default channel model is NtNcable. [Channel configuration](../README.md#configure-path-attenuation-and-interference)

```mermaid
sequenceDiagram
    participant App as Caller
    participant Sim as PhySimulation
    participant Process as PhyProcess
    participant PHY as Native PHY
    participant Interferer as Native interference device
    App->>Sim: Reserve devices and managed interference IDs
    App->>Sim: configure_channel(ChannelAttenuation)
    App->>Sim: Enter context
    Sim->>Process: Start PHY with channel and reserved device count
    opt Generated per-path attenuation
        Process->>Process: write_attenuation_matrix()
        Process->>Process: Store matrix and timed curve files
    end
    Process->>PHY: Launch with phy_command()
    opt Managed interference
        Sim->>Sim: Resolve binary and build interference_command()
        Sim->>Interferer: Start burst, WLAN or playback source
        Interferer->>PHY: Register and operate as reserved device
    end
```

Interference settings are data until the associated process starts. Burst and WLAN sources accept simulated time windows, and playback enables selected streams from recorded native CSV files. `interference_binary()` and `interference_command()` also support a caller-managed native interference process. [Attenuation serialization](../src/bs2g4phy/channel.py) · [Interference models](../src/bs2g4phy/interference.py)

<details>
<summary>Interfaces in this flow</summary>

- `ChannelAttenuation`, `StaticAttenuation`, `TimedAttenuation`, `write_attenuation_matrix()`
- `interference.InterferenceSource`, `BurstInterference`, `WlanInterference`, `PlaybackInterference`
- `interference.InterfType`, `WlanConfigSet`, `interference_binary()`, `interference_command()`

</details>

## Wait for a time grant or exchange a native message

`wait()` performs a time-grant request through the asynchronous API. `wait_sync()` is a blocking equivalent with optional interruption and receives the requested timestamp's grant. Each wraps a complete exchange. Call both outside an application-owned `request()` block. For a native extension, use `request()` and consume each complete response before the block ends. [FIFO API](../src/bs2g4phy/device.py)

```mermaid
sequenceDiagram
    participant App as Caller
    participant Conn as PhyConnection
    participant PHY as Native PHY
    alt Asynchronous or blocking time grant
        App->>Conn: await wait(target_us) or wait_sync(target_us)
        Conn->>PHY: WAIT(target_us)
        PHY-->>Conn: WAIT_END when target is granted
        Conn-->>App: Request complete
    else Native command extension
        App->>Conn: Enter request(timeout=...)
        App->>Conn: send(encoded bytes)
        Conn->>PHY: Command and payload
        App->>Conn: response(expected)
        PHY-->>Conn: Reply code
        App->>Conn: receive(size)
        PHY-->>Conn: Reply bytes
        Conn-->>App: Exactly size bytes
        App->>Conn: Exit request
    end
```

A connection has one pending request at a time. A failed or cancelled exchange that has reached the FIFO closes the connection, because unread replies would otherwise remain in its stream. The response API checks the message code and reports disconnection or an unexpected reply. [Request ownership and cleanup](../src/bs2g4phy/device.py)

The [native wire definitions](../src/bs2g4phy/protocol.py) define the request and response records. `protocol.HEADER` and `protocol.TIME` encode scalars. `protocol.WAIT`, `protocol.WAIT_END` and `protocol.DISCONNECT` control grants and connection closure. TX, RX and abort exchanges use the corresponding command IDs and record layouts in that file.

<details>
<summary>Interfaces in this flow</summary>

- `PhyConnection.wait`, `PhyConnection.wait_sync`, `PhyConnection.request`, `PhyConnection.send`, `PhyConnection.receive`, `PhyConnection.response`, `BSIM_IO_TIMEOUT_SECONDS`

</details>

## Send and receive a radio frame

Run each frame exchange inside `request()`. `transmit_frame()` sends TX v1 with a default coding or TX v2 with an explicit coding factor. The inputs use an exclusive TX end and the result is the last occupied PHY tick. RX has a search window and a hard deadline, with `NEVER` representing no deadline. `frequency_offset()` encodes a carrier relative to 2400 MHz. [Frame API](../README.md#transmit-and-receive-frames)

```mermaid
sequenceDiagram
    participant App as Caller
    participant Conn as PhyConnection
    participant PHY as Native PHY
    App->>Conn: Enter request()
    alt Transmit
        App->>Conn: transmit_frame(packet, start_us=..., end_us=...)
        Conn->>PHY: TX or TX_V2 command and bytes
        PHY-->>Conn: TX_END and last occupied tick
        Conn-->>App: Last occupied tick
    else Receive
        App->>Conn: receive_frame() or receive_frame_v2()
        Conn->>PHY: RX or RX_V2 command
        alt Address acquired
            PHY-->>Conn: Address response with candidate bytes
            opt v1 receive
                Conn->>App: on_address(address timestamp)
            end
            Conn->>Conn: Read candidate bytes
            alt Candidate packet size within limits
                Conn->>PHY: RX_CONTINUE or RX_V2_CONTINUE
                PHY-->>Conn: RX_END or RX_V2_END
            else Candidate size rejected
                Conn->>PHY: RX_STOP
            end
        else Search ends before acquiring an address
            PHY-->>Conn: RX_END or RX_V2_END
        end
        Conn-->>App: Reception(packet, size, status, address_us, last_us, rssi_dbm)
    end
    App->>Conn: Exit request
```

`Reception.has_frame` accepts nonempty frames with status `OK` or `CRC_ERROR`. Check `crc_ok` when successful CRC is required. The PHY can supply candidate bytes even when the final status does not indicate a usable frame. With RX v2 `prelocked=True`, the reception follows the previous transmitter lock and ignores the next address and search limit. [Receive response handling](../src/bs2g4phy/device.py)

<details>
<summary>Interfaces in this flow</summary>

- `PhyConnection.transmit_frame`, `PhyConnection.receive_frame`, `PhyConnection.receive_frame_v2`, `frequency_offset`, `NEVER`
- `Reception`, `Reception.packet`, `Reception.size`, `Reception.status`, `Reception.address_us`, `Reception.last_us`, `Reception.rssi_dbm`, `Reception.has_frame`, `Reception.crc_ok`, `Modulation`, `Modulation.LE_1M`, `Modulation.LE_2M`, `Modulation.LE_CODED`, `RxStatus`, `RxStatus.OK`, `RxStatus.CRC_ERROR`, `RxStatus.HEADER_ERROR`, `RxStatus.NO_SYNC`, `RxStatus.IN_PROGRESS`

</details>

## Pause a radio operation and reevaluate

A caller can set `recheck_us` and provide an asynchronous `AbortReevaluation` callback when opening a request. The PHY pauses at the agreed tick and sends the `ABORT_REEVAL` message header. `PhyConnection` uses its stored `recheck_us` as the callback's current time.

```mermaid
sequenceDiagram
    participant App as Caller and reevaluate()
    participant Conn as PhyConnection
    participant PHY as Native PHY
    App->>Conn: Enter request(recheck_us=..., reevaluate=...)
    App->>Conn: transmit_frame() or receive_frame()
    Conn->>PHY: Start operation with recheck time
    loop The PHY reaches a recheck
        PHY-->>Conn: ABORT_REEVAL
        Conn->>App: await reevaluate(recheck_us, abort_us)
        App-->>Conn: New abort and recheck times
        Conn->>PHY: ABORT_REEVAL_RESPONSE
    end
    PHY-->>Conn: Final TX or RX response
    Conn-->>App: Operation result
```

The callback supplies an abort limit at or after the current tick and a subsequent recheck strictly after it, or `NEVER`. The abort applies to later frames in the same request. The I/O watchdog restarts after the callback returns. If reevaluation fails while the request is paused, the connection attempts to end the paused request before closing. [Pause handling](../src/bs2g4phy/device.py) · [Recheck tests](../tests/device_test.py)

<details>
<summary>Interfaces in this flow</summary>

- `AbortReevaluation`, `PhyConnection.abort_us`

</details>

## Exchange a BLE LE Coded frame

The coding indicator is sent at S=8 with the access address. The second segment uses the selected S=2 or S=8 rate. Keep both segments in one `request()` so the second RX can use the previous lock and both segments share the abort limit. [LE Coded implementation](../src/bs2g4phy/ble.py)

```mermaid
sequenceDiagram
    participant App as Caller
    participant Coded as bs2g4phy.ble
    participant Conn as PhyConnection
    App->>Conn: Enter request()
    alt Transmit
        App->>Coded: transmit_coded()
        Coded->>Conn: transmit_frame(CI, S=8, access address)
        Conn-->>Coded: First segment's last tick
        Coded->>App: on_time(last_us)
        opt Second segment starts before abort
            Coded->>Conn: transmit_frame(frame, selected S)
            Conn-->>Coded: Second segment's last tick
            Coded->>App: on_time(last_us)
        end
    else Receive
        App->>Coded: receive_coded()
        Coded->>Conn: receive_frame_v2(CI, S=8, prelocked=False)
        Conn-->>Coded: Indicator reception
        Coded->>App: on_time(last_us)
        opt Valid CI with time remaining
            Coded->>Conn: receive_frame_v2(frame, selected S, prelocked=True)
            Conn-->>Coded: Frame reception
            Coded->>App: on_time(last_us)
        end
        Coded-->>App: Reception and coding, or None
    end
    App->>Conn: Exit request
```

RX may retry the indicator search while its window is open. It returns `None` when the usable frame is missing or fails the size checks. A CRC-error frame may be returned when the PHY reports its data. [LE Coded tests](../tests/ble_test.py)

<details>
<summary>Interfaces in this flow</summary>

- `ble.transmit_coded`, `ble.receive_coded`

</details>

## Own the native process directly

Use `PhyProcess` when the application allocates device IDs and coordinates registration itself. `find_phy()` resolves the executable under an explicit build directory or `BSIM_OUT_PATH`. `phy_command()` produces an argument list for direct process ownership. For generated channel paths, serialize the matrix before calling `phy_command()` yourself. [Process helpers](../src/bs2g4phy/process.py)

```mermaid
sequenceDiagram
    participant App as Caller
    participant Process as PhyProcess or caller-managed subprocess
    participant Files as Build and state directories
    participant PHY as Native PHY
    App->>Files: find_phy() and missing_outputs()
    App->>Process: Create and enter PhyProcess, or launch phy_command()
    Process->>PHY: Start native executable
    PHY-->>Files: Create phy_ready_path(state_dir)
    App->>Files: Wait for readiness and then connect participants
    App->>Files: Wait for device_lock_paths(state_dir, count)
    App->>Files: Read simulation_results_directory() and logs
    App->>PHY: Close participant connections
    App->>Process: Leave context or stop owned process
```

`PhyProcess` requires a fresh state directory and removes the state it creates. Preparation and cleanup block on wall time. With direct process ownership, the caller also owns these directories and the subprocess cleanup. [Process lifecycle](../src/bs2g4phy/process.py)

<details>
<summary>Interfaces in this flow</summary>

- `PhyProcess`, `PhyProcess.__enter__`, `PhyProcess.__exit__`, `PhyProcess.binary`, `PhyProcess.process`, `PhyProcess.required_libraries`, `PhyProcess.state_dir`, `PhyProcess.results_dir`, `PhyProcess.sim_id`, `PhyProcess.device_count`, `PhyProcess.log_dir`, `PhyProcess.dump`, `PhyProcess.crc_error_data`, `PhyProcess.modem`, `PhyProcess.channel`
- `find_phy`, `missing_outputs`, `phy_binary`, `phy_command`, `phy_ready_path`, `device_lock_paths`, `device.device_lock_path`, `simulation_directory`, `simulation_root`, `simulation_results_directory`

</details>
