# Logs and captures

English | [简体中文](zh-CN/artifacts.md)

Each test keeps its own logs and captures, so a failure can be traced from a Host's console through HCI to the simulated radio.

## Output directory

pytest prints the run directory when the session starts.

```text
[bsworld] log dir: /tmp/run-<timestamp>/<uid>
```

The base directory defaults to `/tmp`. Change it with `--out-dir` or the `OUT_DIR` environment variable. `RUN_UID` sets `<uid>`, which is otherwise random. All pytest-xdist workers of a session share the run directory.

Each test writes to `log/<test file path without .py>/<test name>/` in the run directory. For example, `tests/integration/uml/nuttx/test_btsak.py::test_bumble_scans_nuttx_advertising` produces:

```text
/tmp/run-<timestamp>/<uid>/log/tests/integration/uml/nuttx/test_btsak/test_bumble_scans_nuttx_advertising/
├── bsworld.log
├── babblesim/
│   ├── phy.log
│   └── ellisys.bttrp
├── uml/nuttx/
│   ├── nuttx.log
│   ├── hci0.snoop
│   └── radio0.pcapng
└── bumble/scanner/
    ├── hci1.snoop
    └── radio1.pcapng
```

## Files

| File | Contents |
|---|---|
| `bsworld.log` | Simulation ID, each Guest launch with its command, working directory and PID, and warnings such as a process exiting with an error, followed by the last 20 lines of its log. Timestamps are wall-clock time. |
| `babblesim/phy.log` | Output of the BabbleSim PHY process. Often empty. |
| `babblesim/interf_<id>.log` | Output of the interference process with PHY device ID `<id>`. |
| `babblesim/ellisys.bttrp` | Transmissions of all Controllers in the test, for import into Ellisys. |
| `babblesim/att_matrix.txt`, `timed_att_*.txt` | Attenuation matrix and time-varying path curves passed to the PHY. Written only when the test sets static or timed paths. |
| `<log_subdir>/hci<N>.snoop` | BTSnoop capture of the H4 traffic between a Host and Controller `<N>`. `<log_subdir>` defaults to `controllers/hci<N>`. |
| `<log_subdir>/radio<N>.pcapng` | Packets Controller `<N>` transmitted and received. |
| `<log_subdir>/<label>.log` | Console output of a UML Guest. `<log_subdir>` defaults to `uml/<label>` (so the default path is `uml/<label>/<label>.log`). |

BSWorld chooses one wall-clock start for BTSnoop, PCAPNG and the system time in UML Guests. It defaults to the Unix epoch (1970-01-01 00:00 UTC, or 08:00 in UTC+8). Set `BSWORLD_START_TIME` before running pytest to override it with an ISO 8601 datetime that includes a UTC offset, such as `2026-12-12T09:30:00+08:00`. The Ellisys trace records elapsed simulation time in nanoseconds, and kernel uptime timestamps count from the Guest's boot. For capture formats and how to open them, see [BSController](../components/bscontroller/README.md#hci-and-radio-captures).

See [Controller capture and shutdown](../components/bscontroller/docs/msc.md#capture-and-shutdown) for when each writer records and flushes packets.

To follow a Guest console while the test runs, use `tail -f` on its log file:

```sh
tail -f /tmp/run-<timestamp>/<uid>/log/tests/integration/uml/nuttx/test_btsak/test_bumble_scans_nuttx_advertising/uml/nuttx/nuttx.log
```

## Investigating a failure

1. Read the pytest traceback. A failure during startup names the stage or the missing file. Then check `bsworld.log` for Guest startup and `babblesim/phy.log` for the PHY.
2. Read the Guest console log for the last state the Host reported and the line `wait_log()` waited for.
3. Check `hci<N>.snoop` for the Host commands and Controller events.
4. Check `radio<N>.pcapng` for what a Controller sent and received, and `ellisys.bttrp` for the timeline across Controllers.
5. For an unexpected radio path, compare the device IDs, directions and times in `att_matrix.txt` and `timed_att_*.txt`.

Teardown deletes the BabbleSim state directory and the Unix sockets. Everything in the log directory stays.
