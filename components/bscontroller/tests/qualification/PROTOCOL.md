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

## Running tests

Run the full qualification suite from `components/bscontroller` using the [test setup instructions](../README.md#run). Use these commands to select a subset.

`tests/qualification` also holds regression tests without a specification identifier, such as the Lower Tester checks in [peer_test.py](peer_test.py). The last command below lists them.

```sh
# Run the HCI tests only.
python -m pytest tests/qualification/hci -n auto --dist worksteal -v -rs

# Select one case by its specification identifier.
python -m pytest tests/qualification -k 'LL/DDI/SCN/BV-88-C' -v -rs

# List the regression tests.
python -m pytest tests/qualification --collect-only -q -k 'not HCI/ and not LL/'

# Run with the IUT reading the tester's messages every 33 ms instead of 100 ms.
BSIM_IUT_STEP_US=33000 python -m pytest tests/qualification -n auto --dist worksteal -q
```

## HCI latency

The IUT is the Controller. Each air case uses a Lower Tester and an Upper Tester on one simulation clock.

- The Lower Tester, `tester`, drives the air on its PHY device. [air_tester.py](air_tester.py) manages RF I/O and timed roles. [packets.py](packets.py) builds and decodes raw PDUs and computes channel selection, the CRC, airtime and window widening without the Controller's code. Every Lower Tester frame carries the Lower Tester's CRC, inverted in the invalid-CRC stimuli, and each frame its radio accepts must carry the CRC it computes. The test function is its sequence.
- The Upper Tester, `tester.ut`, drives the IUT's HCI. Its test-facing HCI API lives in [hci_tester.py](hci_tester.py) and its in-thread runner lives in [upper_tester.py](upper_tester.py). It performs predefined HCI steps, `async def steps(ut, ...)`, at the IUT's HCI, on the IUT's thread and time: `tester.ut.perform(steps, ..., at_us=)` has it perform them at a set IUT time and returns at once. `tester.ut.command()`, `issue()` and `send()` are the steps of one command or packet. Steps that must react to an event within milliseconds of a radio event take the event on the IUT's side: a PAwR response in its response slot (`pawr.respond`), ACL data for one connection event, ISO SDUs as an audio Host streams them (`iso.IsoSource`).

HCI defines no latency, so a case must not depend on when the IUT acts on a command. While the test waits for the Upper Tester or the IUT, the Lower Tester keeps up the roles it names, as a conformance tester's Lower Tester does with no test step due: `tester.serve(link, cis, until=run)`, or the `serving=` keyword of `tester.ut.command()`, `event()`, `expect()` and `finish()`. A role is a connection, a CIS, a periodic train, a BIG, or advertising. Such a wait fails if it does not name every role the Lower Tester keeps up. A test step that observes the IUT's air after a command serves events until the IUT acts, instead of expecting the IUT to act in a given event. The Lower Tester judges the outcome on air.

Both HCI drivers accept a `within_us` budget. Direct HCI tests use wall time and air tests use simulation time. `serving=` takes RF roles in air tests.

A request of the test reaches the Upper Tester at an exact IUT time, one handoff later at the earliest (`tester.ut.handoff_us`). The IUT reads the tester's requests once per step of simulation time. The step therefore changes only the run time: the results, the IUT's air and its HCI, with their times, are the same at any step. Check a change at steps that are not multiples of each other, such as 100 and 33 ms. The handoff sets when the Upper Tester starts its steps: with a longer one, observation windows measured from a Lower Tester step can expire. Use the default handoff for a full qualification run.

## Environment

- `BSIM_OUT_PATH`: the BabbleSim build. Without it, the air cases skip.
- `BSIM_IUT_STEP_US`: the IUT's step, in microseconds of simulation time; at most the handoff. Default 100000, the Controller's own step.
- `BSIM_IUT_HANDOFF_US`: the handoff, in microseconds of simulation time. Default 128000.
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
