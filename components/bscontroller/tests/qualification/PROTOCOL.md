# BSController protocol tests

This suite checks BSController HCI commands, events, and Link Layer behavior for development verification. The cases draw on HCI.TS.p39, LL.TS.p28, and the Bluetooth Core Specification.

## Coverage

The suite covers discovery, advertising, connections, timing, packet encoding, frequency hopping, security, and data transfer. The selected cases include privacy, Decision-Based Advertising Filtering (DBAF), BIS broadcasting and synchronized reception, and CIS.

Each case is named after its test specification identifier, such as `LL/DDI/SCN/BV-88-C`. Count the cases with `python -m pytest tests/qualification --collect-only -q`.

| Directory | Source chapter | Test file |
|---|---|---|
| `hci/` | 4.3 Generic Events | [generic_events_test.py](hci/generic_events_test.py) |
| `hci/` | 4.4 Device Setup | [device_setup_test.py](hci/device_setup_test.py) |
| `hci/` | 4.5 Controller Flow Control | [controller_flow_control_test.py](hci/controller_flow_control_test.py) |
| `hci/` | 4.6 Controller Information | [controller_information_test.py](hci/controller_information_test.py) |
| `hci/` | 4.7 Device Discovery | [device_discovery_test.py](hci/device_discovery_test.py) |
| `hci/` | 4.8 Host Flow Control | [host_flow_control_test.py](hci/host_flow_control_test.py) |
| `hci/` | 4.10 Controller Configuration | [controller_configuration_test.py](hci/controller_configuration_test.py) |
| `hci/` | 4.11 Controller Setup | [controller_setup_test.py](hci/controller_setup_test.py) |
| `hci/` | 4.13 LE Connection Management | [connection_management_test.py](hci/connection_management_test.py) |
| `hci/` | 4.14 LE Power Control | [power_control_test.py](hci/power_control_test.py) |
| `hci/` | 4.15.1 Connected Isochronous Streams | [connected_isochronous_test.py](hci/connected_isochronous_test.py) |
| `hci/` | 4.15.2 Broadcast Isochronous Streams | [broadcast_isochronous_test.py](hci/broadcast_isochronous_test.py) |
| `hci/` | 4.17 Event Versioning | [event_versioning_test.py](hci/event_versioning_test.py) |
| `ll/` | 4.2 Advertising and Advertising Sets | [device_discovery_test.py](ll/device_discovery_test.py) |
| `ll/` | 4.2 Active and Passive Scanning | [scanning_test.py](ll/scanning_test.py) |
| `ll/` | 4.2 Scan Filtering and Advertiser Monitoring | [scan_filtering_test.py](ll/scan_filtering_test.py) |
| `ll/` | 4.2 Periodic Advertising | [periodic_advertising_test.py](ll/periodic_advertising_test.py) |
| `ll/` | 4.2 Periodic Synchronization | [periodic_sync_test.py](ll/periodic_sync_test.py) |
| `ll/` | 4.3 Connection Establishment | [connection_test.py](ll/connection_test.py) |
| `ll/` | 4.3 ACL Data, Acknowledgment and Termination | [acl_data_test.py](ll/acl_data_test.py) |
| `ll/` | 4.3 Connection Parameters | [connection_parameters_test.py](ll/connection_parameters_test.py) |
| `ll/` | 4.3 PHY Update | [phy_update_test.py](ll/phy_update_test.py) |
| `ll/` | 4.3 Data Length Update | [data_length_test.py](ll/data_length_test.py) |
| `ll/` | 4.3 Feature Exchange and Long LL Control PDUs | [feature_exchange_test.py](ll/feature_exchange_test.py) |
| `ll/` | 4.3 Version Exchange | [version_exchange_test.py](ll/version_exchange_test.py) |
| `ll/` | 4.3 Connection Subrating | [subrating_test.py](ll/subrating_test.py) |
| `ll/` | 4.3 Connection Rate | [connection_rate_test.py](ll/connection_rate_test.py) |
| `ll/` | 4.3.7 Periodic Advertising Sync Transfer | [sync_transfer_test.py](ll/sync_transfer_test.py) |
| `ll/` | 4.4 Timing | [timing_test.py](ll/timing_test.py) |
| `ll/` | 4.4 Frame Space Update | [frame_space_test.py](ll/frame_space_test.py) |
| `ll/` | 4.5 Encoding | [encoding_test.py](ll/encoding_test.py) |
| `ll/` | 4.6 Frequency Hopping | [frequency_hopping_test.py](ll/frequency_hopping_test.py) |
| `ll/` | 4.7 Packet Handling | [packet_handling_test.py](ll/packet_handling_test.py) |
| `ll/` | 4.8 Security | [security_test.py](ll/security_test.py) |
| `ll/` | 4.9 Data Flow | [data_flow_test.py](ll/data_flow_test.py) |
| `ll/` | 4.10 Connected Isochronous Stream | [connected_isochronous_test.py](ll/connected_isochronous_test.py) |
| `ll/` | 4.10 CIS Establishment | [cis_setup_test.py](ll/cis_setup_test.py) |
| `ll/` | 4.10 CIS Timing and Maintenance | [cis_timing_test.py](ll/cis_timing_test.py) |
| `ll/` | 4.10 CIS Data and Security | [cis_data_test.py](ll/cis_data_test.py) |
| `ll/` | 4.10 CIS Data Paths | [cis_data_path_test.py](ll/cis_data_path_test.py) |
| `ll/` | 4.11 Broadcast Isochronous Streams | [broadcast_isochronous_test.py](ll/broadcast_isochronous_test.py) |
| `ll/` | 4.12 Isochronous Testing | [isochronous_testing_test.py](ll/isochronous_testing_test.py) |
| `ll/` | 4.13 PCL | [power_control_test.py](ll/power_control_test.py) |

HCI.TS 4.8 Host Flow Control covers event masks and event filters, and [host_flow_control_test.py](hci/host_flow_control_test.py) runs its LE Set Event Mask case, `HCI/HFC/BV-04-C`. HCI.TS 4.5 Controller Flow Control covers data from the Host to the Controller. Neither HCI.TS.p39 nor LL.TS.p28 has a case for Controller to Host flow control: HCI Set Controller To Host Flow Control, Host Buffer Size and Host Number Of Completed Packets (Vol 4, Part E, 7.3.38 to 7.3.40), and the Link Layer receive buffers that fill when the Host holds its buffers (Vol 6, Part B, 4.5.9.1). The unit tests [host_flow_scenario_test.py](../unit/hci/host_flow_scenario_test.py) and [receive_buffer_test.py](../unit/linklayer/llcp/receive_buffer_test.py) and the sample [host_flow_control.py](../../samples/host_flow_control.py) cover it instead.

## Running tests

Run the full qualification suite from `components/bscontroller` using the [test setup instructions](../README.md#run). Use these commands to select a subset.

`tests/qualification` also holds regression tests without a specification identifier, such as the Lower Tester checks in [peer_test.py](peer_test.py). The last command below lists them.

```sh
# Run the HCI tests only.
python -m pytest tests/qualification/hci -n auto -v -rs

# Select one case by its specification identifier.
python -m pytest tests/qualification -k 'LL/DDI/SCN/BV-88-C' -v -rs

# List the regression tests.
python -m pytest tests/qualification --collect-only -q -k 'not HCI/ and not LL/'

# Run with the IUT's sync points every 10 ms instead of 100 ms.
BSIM_IUT_SYNC_US=10000 python -m pytest tests/qualification -n auto -q
```

## Testers

The IUT is the Controller. Each air case uses a Lower Tester and an Upper Tester on one simulation clock. Each module depends only on the ones above it in this list:

- [hci_rules.py](hci_rules.py) holds the HCI rules both sides apply in any thread: which packets match, which reply answers a command, and how long a wait for one lasts. [hci_commands.py](hci_commands.py) builds the HCI commands the cases use, with their default parameters. [packets.py](packets.py) builds and decodes raw PDUs and computes channel selection, the CRC, airtime and window widening without the Controller's code.
- [upper_tester.py](upper_tester.py) is the Upper Tester's runner at the IUT's HCI, in the IUT's thread. It performs predefined HCI steps, `async def steps(ut, ...)`, on the IUT's loop and time, and reports each HCI packet to the test's side.
- [hci_tester.py](hci_tester.py) is the Upper Tester as the test sees it, `tester.ut`. `tester.ut.perform(steps, ...)` has the runner perform steps at the IUT's next sync point and returns the run at once; `tester.ut.finish(run)` waits for its result, and `tester.ut.run(steps, ...)` does both. `command()`, `issue()` and `send()` are the steps of one command or packet. Steps call `ut.command()` as the test does, so a test runs consecutive commands as one script, at one sync point, instead of one command per sync point; the shared sequences in [hci_commands.py](hci_commands.py), such as `set_extended_data`, are such steps. A case that must know when the steps start, or must have them start at a given time, sets `at_us=`, at `tester.ut.next_sync_us` at the earliest. `event()`, `take()`, `take_all()` and `seen()` read the IUT's events. To wait, it calls the Lower Tester's `serve()`, which it is given, and knows nothing else of the Lower Tester.
- [air_tester.py](air_tester.py) is the Lower Tester, `tester`, on its PHY device: RF I/O and `serve()`, which serves the Lower Tester's roles while the test waits. A role (`Role`) is a connection, a CIS, a periodic train, a BIG, or advertising; it hears each packet the tester receives and each HCI event the IUT reports, and a role that ends with the IUT's side of it, such as a connection on a Disconnection Complete, ends itself there. Every Lower Tester frame carries the Lower Tester's CRC, inverted in the invalid-CRC stimuli, and each frame its radio accepts must carry the CRC it computes.
- The Lower Tester's procedures build on these: [peer.py](peer.py) is the connection peer, `PeerLink`, which alone moves its connection's events, sequence numbers and anchors; [connection.py](connection.py), [discovery.py](discovery.py), [privacy.py](privacy.py), [security.py](security.py), [periodic.py](periodic.py), [pawr.py](pawr.py), [transfer.py](transfer.py), [iso.py](iso.py), [cis.py](cis.py) and [decision.py](decision.py) hold the procedures of their features.

The test function is the case's sequence. Steps that must react to an event within milliseconds of a radio event take the event on the IUT's side: a PAwR response in its response slot (`pawr.respond`), ACL data for one connection event, ISO SDUs as an audio Host streams them (`iso.IsoSource`).

HCI defines no latency, so a case must not depend on when the IUT acts on a command. While the test waits for the Upper Tester or the IUT, the Lower Tester keeps up the roles it names, as a conformance tester's Lower Tester does with no test step due: the `serving=` keyword of `tester.ut.command()`, `event()`, `run()` and `finish()`, or `tester.serve(link, cis, until=condition)`. Such a wait fails if it does not name every role the Lower Tester keeps up. A test step that observes the IUT's air after a command serves events until the IUT acts, instead of expecting the IUT to act in a given event. The Lower Tester judges the outcome on air.

Both HCI drivers accept a `within_us` budget. Direct HCI tests use wall time and air tests use simulation time. `serving=` takes RF roles in air tests.

### Sync points

The tester and the IUT exchange messages at the IUT's sync points, each multiple of the sync interval of simulation time, 100 ms by default. At a sync point the IUT reads what the tester sent before it, even in the middle of a TX or RX: a request without `at_us` starts there, and `at_us` can be no earlier (`tester.ut.next_sync_us`). While it waits, the tester checks its condition at each sync point, where it sees what the IUT reported up to then, and after each event of a role it serves; it does not poll in between.

The results therefore depend on the interval, and at one interval they repeat exactly: compare the IUT's air and its HCI with a run at the same interval. Every case must pass at any interval; check a change of the Upper Tester or of HCI timing at a second interval, such as 10 ms.

A short interval wakes the IUT more often: at each sync point its PHY request pauses so that it can read its inbox, which costs a PHY round trip and a pass of the Link Layer's planning. A long one makes each command take longer to reach the IUT, so cases with many commands pass more simulation time. Cases that pass long stretches of air time with few commands, such as the sync transfer cases, run faster at a long interval, and cases with many commands at a short one. Over the whole suite 100 ms is the fastest, hence the default; 10 ms keeps the Host's latency closer to that of a Host on the device.

## Environment

- `BSIM_OUT_PATH`: the BabbleSim build. Without it, the air cases skip.
- `BSIM_IUT_SYNC_US`: the interval of the IUT's sync points, in microseconds of simulation time. Default 100000.
- `BSIM_SCAN_MAX_CODED_RANGE_M`: the LE Coded scan range, in meters, for cases that model propagation delay. Default 0, for colocated devices.

## Interpreting results

A pytest `passed` result means the executed assertions passed. A selected procedure that completes records its protocol verdict and any limitations in `protocol.log`. The terminal summary counts `PASS` and `PARTIAL` separately. With `--junitxml`, each completed case also records its `protocol_verdict` in the XML report. Pytest reports failures and skips.

| Result | Meaning |
|---|---|
| `PASS` | The checks passed with no timing or source limitation declared. |
| `PARTIAL` | The executed checks passed with a declared limitation. Read the case description to assess the result. |
| `FAILED` | A check or execution failed. Inspect the pytest failure, any protocol log, and relevant packets. |
| `SKIPPED` | The procedure did not run or did not complete. The reason appears in the pytest report. |

A successful procedure reports `PARTIAL` when it carries either of these markers. Some cases carry both.

- `limited` marks sub-microsecond timing requirements that the test approximates at 1 µs resolution.
- `source_conflict` marks unresolved steps, branches, or verdict requirements in the source. The case description explains their effect.

Controller capabilities and the test environment affect which cases run; see [Run](../README.md#run) for when RF cases skip. Check the executed case count and skip reasons when reading the results.

## Logs and limitations

Once a selected procedure starts, `protocol.log` records its identifier, description, parameters, and trace. RF cases that start the PHY can also produce `hci.snoop`, `controller.log`, and `phy.log`.

Find these files in the per-case pytest temporary directory. Use `--basetemp` to choose its root.

For a failed or partial result, look up the case by identifier and compare its log with the steps, expected result, and `Reference` in the case description. Consult `Source Correction` for any documented interpretation of the test specification. Use the timing precision stated in the case to interpret RF results.
